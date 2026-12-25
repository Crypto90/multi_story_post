"""Publishes prepared posts when the stream starts.

There are two ways to learn about the start, and both may be used together:

* OBS, or any other program, calls POST /api/live. That works for every platform and needs no registration.
* Castwerk asks the official interface of Twitch once a minute, after the user has connected their account.

A post must never go out twice for one evening, and never for a stream that is not there. So everything that counts is
written down in the same transaction that queues the posts. A stream that breaks off and comes back is still the same
one, an old stream is no news, and every start that waits has an end: it goes out, or it is dropped with a note.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import clock
from .compose import check_target
from .db import Database
from .events import Bus
from .keys import ApiKeys
from .language import tr
from .vault import Vault

LOG = logging.getLogger("castwerk")
# A public client ID, as Twitch intends it for programs that run at home. Empty: users enter one of their own.
CLIENT_ID = ""
ID, API = "https://id.twitch.tv/oauth2", "https://api.twitch.tv/helix"
DEVICE = "urn:ietf:params:oauth:grant-type:device_code"
POLL, SLOWER = 60, 300  # seconds between two questions to Twitch, and after an error
CONFIRM = timedelta(minutes=5)  # Twitch may need that long to notice a stream which OBS has announced
CACHE = timedelta(minutes=5)  # and that long it may still show one that is over
LATE = timedelta(minutes=15)  # Castwerk was off: a start that is overdue by more than this is not announced any more
BREAK = timedelta(minutes=15)  # who comes back within this time was never away
OLD = timedelta(minutes=60)  # a stream that has been running longer is no news any more
FRESH = timedelta(minutes=3)  # what Twitch showed within this time counts as running right now
CRASHED = timedelta(hours=12)  # OBS never said that the stream is over: a new start within this time is still the same evening
JUST = timedelta(minutes=3)  # what went out by itself this recently is not sent again by hand
VALID = timedelta(hours=3)  # after that nobody wants to read “I am live”, whatever held the post up
SCRIPT = Path(__file__).parent / "obs-castwerk.lua"
HOLES = ("title", "game", "channel", "link")
SAMPLE = {"title": "The title of your stream", "game": "Your game", "channel": "your_channel", "link": "https://www.twitch.tv/your_channel"}
DEFAULTS = {"delay": 2, "again": 4, "confirm": True}  # minutes to wait before posting, hours until a start counts as a new one, see _needs_twitch
SAME = "A start was noticed soon after the last one, so it counts as the same stream and nothing went out."
RUNNING = "Your stream had been running for more than an hour when Castwerk noticed it, so nothing went out."
OVER = "The stream was over again before anything went out."
MISSED = "Castwerk was off or could not find out more when your stream started, so nothing went out."
TEST = "OBS reported a stream that Twitch does not show, so nothing went out."
BY_HAND = "You had just sent the posts by hand, so they did not go out again when your stream started."
RESTORED = "Your stream had started before Castwerk was restored from a backup, so nothing went out."


class TwitchError(Exception):
    """Twitch gave no answer, or none that says anything about the stream."""


class Disconnected(TwitchError):
    """The user has to connect Twitch again."""


HOLE = re.compile(r"\{(" + "|".join(HOLES) + r")\}")
# \0 stands for a hole that stays empty. What was written around it for its sake goes too, in this order.
BETWEEN = r"[ \t]*[,/|·•–—-]+[ \t]*"
TIDY = [(re.compile(pattern), new) for pattern, new in (
    (r"#\0", "\0"),
    (rf"\0(?:{BETWEEN}|[ \t]+)(?=\0)", ""),  # “{title} – {game}”
    (r"(?:\(\0\)|\[\0\]|[„“”\"«»]\0[“”\"«»]|'\0'|\*+\0\*+|_+\0_+)", "\0"),
    (rf"(?m)^[ \t]*\0{BETWEEN}|{BETWEEN}\0[ \t]*$", ""),
    (rf"({BETWEEN})\0{BETWEEN}", r"\1"),
)]


def fill(text: str, info: dict) -> str:
    """Put what is known about the stream into the text. What nobody knows leaves no gap."""
    if not HOLE.search(text):
        return text
    text = HOLE.sub(lambda hole: str(info.get(hole[1]) or "").replace("\0", "") or "\0", text)
    before = ""
    while before != text:
        before = text
        for pattern, new in TIDY:
            text = pattern.sub(new, text)

    def close(gap: re.Match) -> str:
        edge = gap.start() == 0 or gap.end() == len(text) or text[gap.start() - 1] in "\n([" or text[gap.end()] in "\n.,;:!?)]"
        return "" if edge or gap[0] == "\0" else " "

    return re.sub(r"[ \t]*\0[ \t]*", close, text).strip()


def _filled(value: Any, info: dict) -> Any:
    if isinstance(value, str):
        return fill(value, info)
    if isinstance(value, dict):
        return {key: _filled(part, info) for key, part in value.items()}
    return [_filled(part, info) for part in value] if isinstance(value, list) else value


def filled(post: dict, options: dict, info: dict) -> tuple[dict, dict]:
    """The post and the options of one account with everything filled in."""
    return {**post, **{key: fill(post[key], info) for key in ("title", "text", "link")}}, _filled(options, info)


def left_open(post: dict, options: dict, has_title: bool) -> list[str]:
    """What the public will read as {title}, because only a post that waits for the stream gets it filled in. Somebody may
    want exactly that, for example in a piece of code, so it is no error."""
    shown = {key: options[key] if options.get(key) is not None else post[key] for key in ("title", "text", "link") if has_title or key != "title"}
    found = dict.fromkeys(hole[0] for hole in HOLE.finditer(repr({**options, **shown})))
    return [f"{hole} is only filled in when a post waits for your stream" for hole in found]


class Twitch:
    """The connection to the official interface. All of it is free."""

    def __init__(self, db: Database, vault: Vault) -> None:
        self.db, self.vault = db, vault
        self._lock = asyncio.Lock()
        self._checked, self._failed = 0.0, 0
        self.error = ""

    # ------------------------------------------------------------ what is stored

    @property
    def account(self) -> dict:
        try:
            return self.vault.open(self.db.setting("twitch", ""))
        except ValueError:  # the key of this installation has changed
            return {}

    def _store(self, account: dict) -> None:
        self.db.set_setting("twitch", self.vault.seal(account))

    def _keep(self, account: dict) -> None:
        """Store a renewed connection, unless the user has disconnected it meanwhile."""
        if self.account.get("user_id") != account["user_id"]:
            raise TwitchError("Twitch is not connected any more")
        self._store(account)

    def forget(self) -> None:
        self._store({})
        self.error = ""

    # ------------------------------------------------------------ talking to Twitch

    async def _send(self, method: str, url: str, **more: Any) -> tuple[int, dict]:
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                reply = await client.request(method, url, **more)
        except httpx.HTTPError as error:
            raise TwitchError("Twitch cannot be reached") from error
        try:
            answer = reply.json()
        except ValueError:
            answer = {}
        if reply.status_code == 429 or reply.status_code >= 500:
            raise TwitchError("Twitch is busy")
        return reply.status_code, answer if isinstance(answer, dict) else {}

    async def begin(self, client_id: str) -> dict:
        """Ask for a code that the user confirms on the page of Twitch. Castwerk needs no rights at all, only if Twitch insists a harmless one."""
        for scopes in ("", "user:read:broadcast"):
            status, answer = await self._send("POST", f"{ID}/device", data={"client_id": client_id, "scopes": scopes})
            if status == 200 and answer.get("device_code") and str(answer.get("verification_uri", "")).startswith("https://www.twitch.tv/"):
                return {**answer, "scopes": scopes}
            if "client" in str(answer.get("message", "")).lower():
                break
        raise TwitchError(f"Twitch does not accept this client ID: {answer.get('message') or status}")

    async def finish(self, client_id: str, secret: str, code: dict) -> bool:
        """Wait until the user has confirmed the code. False: it has expired."""
        end, pause = time.monotonic() + int(code.get("expires_in") or 1800), int(code.get("interval") or 5)
        while time.monotonic() < end:
            await asyncio.sleep(pause)
            try:
                status, answer = await self._send(
                    "POST", f"{ID}/token", data={"client_id": client_id, "scopes": code["scopes"], "device_code": code["device_code"], "grant_type": DEVICE},
                )
            except TwitchError:
                continue
            if status == 200 and answer.get("access_token"):
                # Renewing it once shows right now whether this works, and not after four hours in the middle of the night.
                await self._connected(await self._renewed({"client_id": client_id, "secret": secret, **_tokens(answer)}))
                return True
            message = str(answer.get("message", ""))
            if "slow" in message:
                pause += 5
            elif "pending" not in message:
                raise TwitchError(f"Twitch refused the connection: {message or status}")
        return False

    async def _connected(self, account: dict) -> None:
        status, who = await self._send("GET", f"{ID}/validate", headers={"Authorization": f"OAuth {account['access']}"})
        if status != 200 or not who.get("user_id"):
            raise TwitchError("Twitch did not say which account this is")
        self._store({**account, "user_id": who["user_id"], "login": who.get("login") or ""})
        self.error, self._failed, self._checked = "", 0, time.monotonic()

    async def _renewed(self, account: dict) -> dict:
        """A new token. The way to it works only once, so the new one has to be stored before anything uses it."""
        status, answer = await self._send("POST", f"{ID}/token", data={
            "client_id": account["client_id"], "grant_type": "refresh_token", "refresh_token": account["refresh"],
            **({"client_secret": account["secret"]} if account.get("secret") else {}),
        })
        if status == 200 and answer.get("access_token"):
            self._failed = 0
            return {**account, **_tokens(answer)}
        if "secret" in str(answer.get("message", "")):
            raise Disconnected("this app is of the type “Confidential”: enter its secret too, or register one of the type “Public”")
        # Twitch once said this to everybody for three days, although nothing was wrong. So nothing is thrown away here.
        self._failed += 1
        raise (Disconnected if self._failed > 3 else TwitchError)("Twitch does not renew the connection. If this goes on, connect it again")

    async def stream(self) -> dict | None:
        """The stream that is running right now, or None. TwitchError: nobody knows."""
        async with self._lock:
            account = self.account
            if not self._checked or time.monotonic() - self._checked > 3600:  # Twitch demands this at the start and every hour
                status, _ = await self._send("GET", f"{ID}/validate", headers={"Authorization": f"OAuth {account['access']}"})
                if status == 401:
                    self._keep(account := await self._renewed(account))
                self._checked = time.monotonic()
            wanted = {"user_id": account["user_id"], "type": "live", "first": 1}
            for again in (False, True):
                status, answer = await self._send("GET", f"{API}/streams", params=wanted, headers=_headers(account))
                if status != 401 or again:
                    break
                self._keep(account := await self._renewed(account))
        if status != 200 or not isinstance(answer.get("data"), list):
            raise TwitchError(f"Twitch answered: {answer.get('message') or status}")
        found = next((item for item in answer["data"] if item.get("type") == "live" and item.get("id") and item.get("started_at")), None)
        if not found:
            return None
        login = found.get("user_login") or account["login"]
        return {
            "id": str(found["id"]), "started_at": clock.iso(clock.parse(found["started_at"])), "title": str(found.get("title") or ""),
            "game": str(found.get("game_name") or ""), "channel": str(found.get("user_name") or login), "link": f"https://www.twitch.tv/{login}",
        }


def _tokens(answer: dict) -> dict:
    return {"access": answer["access_token"], "refresh": answer.get("refresh_token", "")}


def _headers(account: dict) -> dict:
    return {"Authorization": f"Bearer {account['access']}", "Client-Id": account["client_id"]}


class Watcher:
    def __init__(self, db: Database, bus: Bus, vault: Vault, publisher) -> None:
        self.db, self.bus, self.publisher = db, bus, publisher
        self.keys = ApiKeys(db)
        self.twitch = Twitch(db, vault)
        self.code: dict = {}  # shown to the user while they connect Twitch
        self._connecting: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._told = False  # that Twitch has to be connected again
        self._shown: dict = {}  # what an open page knows
        self._silent = 0  # how often Twitch gave no answer, one after the other

    # ------------------------------------------------------------ what is known

    @property
    def memory(self) -> dict:
        """fired: when posts went out by themselves for the last time. ids: the streams of Twitch that are dealt with.
        seen: when a stream that is dealt with was running for the last time. shown: when Twitch showed any stream.
        obs: what OBS said last, and whether that start is dealt with. waiting: a start that is not dealt with yet.
        restored: when all of this came out of a backup."""
        return {
            "restored": "", "fired": "", "ids": [], "seen": "", "shown": "", "obs": {"started": "", "stopped": "", "dealt": False},
            "waiting": None, "info": {}, "note": "", **self.db.setting("live_memory", {}),
        }

    def _remember(self, **change: Any) -> None:
        self.db.set_setting("live_memory", {**self.memory, **change})

    def setting(self, key: str) -> Any:
        return self.db.setting(f"live_{key}", DEFAULTS[key])

    def _needs_twitch(self) -> bool:
        """Does a start in OBS only count once Twitch shows it too? That keeps tests and streams to other places apart."""
        return bool(self.twitch.account) and bool(self.setting("confirm"))

    @staticmethod
    def _within(moment: str, time: timedelta) -> bool:
        return bool(moment) and clock.now() - clock.parse(moment) < time

    def _obs_runs(self, obs: dict) -> bool:
        return obs["started"] > obs["stopped"] and self._within(obs["started"], timedelta(hours=24))

    # ------------------------------------------------------------ the loop

    async def run(self) -> None:
        pause = 1.0
        while True:
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), pause)
            except TimeoutError:
                pass
            try:
                pause = await self.look()
            except Exception:
                LOG.exception("could not look for the stream")
                pause = SLOWER

    async def look(self) -> float:
        """Ask Twitch, publish what is due, and say in how many seconds to look again."""
        pause, answered = float(POLL), False
        if self.twitch.account:
            try:
                found = await self.twitch.stream()
            except TwitchError as error:
                self._silent += 1
                if self.twitch.account:
                    pause = SLOWER
                    self._trouble(error)
            else:
                self.twitch.error, self._told, self._silent, answered = "", False, 0, True
                self._found(found)
        if self.memory["waiting"]:
            pause = min(pause, self._decide(answered))
        self._end(answered)
        self._forget_old()
        if (now := self.public()) != self._shown:  # an open page notices also what changed by itself, such as the end of a stream
            self._shown = now
            self.bus.send("live")
        return max(pause, 1.0)

    def _forget_old(self) -> None:
        """What Twitch tells about a stream may be kept for a day. When posts went out is Castwerk's own knowledge."""
        memory = self.memory
        if (memory["info"] or memory["ids"]) and not memory["waiting"] and not self._within(memory["shown"], timedelta(hours=23)):
            self._remember(info={}, ids=[])

    def _trouble(self, error: TwitchError) -> None:
        if isinstance(error, Disconnected) and not self._told:
            self._told = True
            self.publisher.tell(f"Castwerk cannot see your stream any more: {error}")
        self.twitch.error = str(error)

    # ------------------------------------------------------------ a start

    def _known(self, started: datetime) -> str:
        """Why this start is no news, or nothing if it is."""
        memory, now = self.memory, clock.now()
        if clock.iso(started) < memory["restored"]:
            return RESTORED
        # The break counts, not the time until somebody noticed that it is over.
        if memory["seen"] and started - clock.parse(memory["seen"]) < BREAK or self._within(memory["fired"], timedelta(hours=self.setting("again"))):
            return SAME
        if memory["obs"]["dealt"] and self._obs_runs(memory["obs"]) and self._within(memory["obs"]["started"], CRASHED):
            return SAME
        return "" if now - started < OLD else RUNNING

    def _wait(self, started: datetime, obs: bool, shown: str = "", info: dict | None = None) -> None:
        now, delay = clock.now(), timedelta(minutes=self.setting("delay"))
        # Twitch shows a stream minutes after its start, and just as long after its end. So without OBS the time runs from now on,
        # or it would be over already, and a short test would count as a stream.
        self._remember(waiting={
            "started": clock.iso(started), "made": clock.iso(now), "due": clock.iso(max(now, (started if obs else now) + delay)),
            "obs": obs, "shown": shown, "missed": 0, "info": info or {},
        }, note="")
        self._wake.set()

    def _drop(self, note: str) -> None:
        self._remember(waiting=None, note=note)
        LOG.info("a start of the stream was dropped: %s", note)
        if note == MISSED and self.db.one("SELECT id FROM posts WHERE status='live'"):
            self.publisher.tell(note)

    def _found(self, stream: dict | None) -> None:
        """What Twitch says right now."""
        memory, now = self.memory, clock.now()
        waiting, obs = memory["waiting"], memory["obs"]
        if stream is None:
            if waiting and waiting["shown"]:
                self._remember(waiting={**waiting, "missed": waiting["missed"] + 1})
            if obs["dealt"] and self._needs_twitch() and memory["shown"] > obs["started"] and not self._within(memory["seen"], BREAK):
                # OBS never said that it is over, because of a power cut for example. Twitch knows better.
                self._remember(obs={**obs, "stopped": max(obs["started"], memory["seen"]), "dealt": False})
            return
        started, stamp = clock.parse(stream["started_at"]), clock.iso(now)
        info = {key: stream[key] for key in ("id", *HOLES)}
        if stream["id"] in memory["ids"]:
            self._remember(shown=stamp, seen=stamp, info=info)
        elif waiting:
            self._remember(shown=stamp, info=info, waiting={**waiting, "info": info, "shown": stamp, "missed": 0})
        elif not self._obs_runs(obs) and clock.iso(started) <= obs["stopped"] and self._within(obs["stopped"], CACHE):
            pass  # OBS has ended it already, Twitch only has not noticed yet
        elif note := self._known(started):
            self._remember(shown=stamp, seen=stamp, info=info, ids=[*memory["ids"], stream["id"]][-20:], note=note)
        else:
            self._remember(shown=stamp, info=info)
            self._wait(started, obs=self._obs_runs(obs), shown=stamp, info=info)

    def _decide(self, answered: bool) -> float:
        """Send, drop or go on waiting. Returns the seconds until the next look. ``answered``: Twitch has just said something."""
        waiting, now = self.memory["waiting"], clock.now()
        due, made, started = (clock.parse(waiting[key]) for key in ("due", "made", "started"))
        if now < due:
            return min((due - now).total_seconds() + 0.5, 20 if waiting["obs"] and not waiting["shown"] else POLL)
        unconfirmed = waiting["obs"] and not waiting["shown"] and self._needs_twitch()
        if not answered and self.twitch.account and 0 < self._silent < 6 and now - due > LATE:
            return 20  # Castwerk is back, but the network may need another moment
        certain = answered and self._within(waiting["shown"], timedelta(seconds=30)) and now - started < 2 * OLD
        if now - (max(due, made + CONFIRM) if unconfirmed else due) > LATE and not certain:
            self._drop(MISSED if not waiting["missed"] else OVER)
        elif unconfirmed:
            if now < made + CONFIRM:
                return 15
            if answered:
                self._drop(TEST)
            else:  # Twitch cannot be asked, so OBS alone is good enough
                self.fire(waiting["info"])
        elif not waiting["missed"] and answered or waiting["obs"] and not (answered and self._needs_twitch()):
            self.fire(waiting["info"])
        elif waiting["missed"] >= 3:  # Twitch loses a running stream now and then for a moment, but not three times in a row
            self._drop(OVER)
        else:
            return 20
        return POLL

    def _moment(self, at: float) -> tuple[datetime, bool]:
        """When something happened in OBS, and whether its clock can be trusted. The script keeps trying for five minutes,
        so a message may be that old. Any other difference is a clock that is wrong."""
        now = clock.now()
        fits = 0 <= now.timestamp() - at <= 600
        return (datetime.fromtimestamp(at, UTC) if fits else now), fits

    def announced(self, info: dict, at: float = 0) -> bool:
        """OBS or another program says that the stream has started. False: that is nothing new."""
        memory = self.memory
        obs, waiting = memory["obs"], memory["waiting"]
        started, exact = self._moment(at)
        if exact and clock.iso(started) <= max(obs["started"], obs["stopped"]):
            return False  # it was on its way for so long that it has been overtaken, or it came twice
        note = "" if waiting else self._known(started)
        self._remember(obs={"started": clock.iso(started), "stopped": obs["stopped"], "dealt": bool(note)})
        if waiting:
            self._remember(waiting={**waiting, "obs": True, "info": waiting["info"] or info})
        elif note:
            self._remember(note=note, **({"seen": clock.iso(clock.now())} if note == SAME else {}))
        else:
            self._wait(started, obs=True, info=info)
        self.bus.send("live")
        return not waiting and not note

    def stopped(self, at: float = 0) -> None:
        memory = self.memory
        obs, stop = memory["obs"], clock.iso(self._moment(at)[0])
        if stop < obs["started"] or stop < obs["stopped"]:
            return  # that was the test before the stream that is running now
        self._remember(obs={"started": obs["started"], "stopped": stop, "dealt": False})
        if memory["waiting"]:
            self._drop(OVER)
        elif obs["dealt"]:
            self._remember(seen=max(memory["seen"], stop))
        self.bus.send("live")

    # ------------------------------------------------------------ publishing

    def _end(self, answered: bool) -> None:
        """The stream is over for good, not only for a break: what limits or a pause have held up until now stays at home."""
        memory, obs = self.memory, self.memory["obs"]
        if not memory["seen"] or self._within(memory["seen"], BREAK) or obs["dealt"] and self._obs_runs(obs):
            return
        if answered or obs["stopped"] >= memory["seen"]:  # somebody has said so, and it is not only that Twitch cannot be asked
            last = clock.iso(clock.parse(memory["seen"]) + BREAK)
            self.db.run("UPDATE posts SET valid_until=? WHERE valid_until > ? AND scheduled_at <= ?", last, last, memory["seen"])

    def fire(self, info: dict, chosen: list[int] | None = None) -> int:
        """Queue the posts that wait for the stream. Returns how many. ``chosen``: the user sends these by hand."""
        now, by_hand = clock.now(), chosen is not None
        stamp, account = clock.iso(now), self.twitch.account
        if login := account.get("login"):
            info = {"channel": login, "link": f"https://www.twitch.tv/{login}", **{key: value for key, value in info.items() if value}}
        with self.db.transaction():
            memory = self.memory
            posts = self.db.all("SELECT * FROM posts WHERE status='live' ORDER BY id")
            recent = JUST if by_hand else timedelta(hours=self.setting("again"))
            wanted = [post for post in posts if (not by_hand or post["id"] in chosen) and not self._within(post["live_at"], recent)]
            for post in wanted:
                self._queue(post, info, now)
            if by_hand:
                self._remember(note="")
            else:
                self._remember(
                    seen=stamp, fired=stamp if posts else memory["fired"], ids=[*memory["ids"], *([info["id"]] if info.get("id") else [])][-20:],
                    waiting=None, obs={**memory["obs"], "dealt": self._obs_runs(memory["obs"])}, note=BY_HAND if len(wanted) < len(posts) else "",
                )
        self.bus.send("posts")
        self.bus.send("live")
        self.publisher.wake()
        return len(wanted)

    async def now(self, chosen: list[int]) -> int:
        """Send these posts by hand, with what is true at this moment and not with what was true yesterday."""
        found = None
        if self.twitch.account:
            try:
                found = await self.twitch.stream()
            except TwitchError as error:
                LOG.info("Twitch was not asked before the posts went out: %s", error)
        waiting = self.memory["waiting"]
        return self.fire(found or (waiting["info"] if waiting else {}), chosen)

    def _queue(self, post: dict, info: dict, moment: datetime) -> None:
        now = clock.iso(moment)
        once = post["on_live"] == "once"
        targets = self.db.all("SELECT * FROM targets WHERE post_id=? ORDER BY id", post["id"])
        ready, _ = filled(post, {}, info)
        values = {
            "title": ready["title"], "text": ready["text"], "link": ready["link"], "status": "scheduled", "scheduled_at": now, "updated_at": now,
            "valid_until": clock.iso(moment + VALID),
        }
        if once:
            self.db.update("posts", post["id"], **values, on_live="")
        else:
            self.db.update("posts", post["id"], live_at=now)
            copy = self.db.insert(
                "posts", brand_id=post["brand_id"], media=post["media"], timezone=post["timezone"], created_at=now, **values,
            )
        for target in targets:
            options = self._fitting(post, target, info)
            if not once:
                self.db.insert("targets", post_id=copy, account_id=target["account_id"], post_type=target["post_type"], options=options, status="queued", due_at=now)
            elif target["status"] == "running":  # it is being rehearsed right now, and goes out directly afterwards
                self.db.update("targets", target["id"], options=options, resume="queued", due_at=now)
            else:
                self.db.update("targets", target["id"], options=options, status="queued", due_at=now, error="", hint="")

    def _fitting(self, post: dict, target: dict, info: dict) -> dict:
        """The options of one account. Long names from the stream are cut where the text would not fit otherwise."""
        account = self.db.one("SELECT * FROM accounts WHERE id=?", target["account_id"])
        whole, options = filled(post, target["options"], info)

        def cut(name: str, most: int) -> str:
            text = str(info.get(name) or "")
            return text if len(text) <= most else f"{text[:most].rstrip()}…" if most else ""

        # The game first: it is long in the answer of a poll, which takes 25 characters, while the title still fits into the text.
        for title, game in ((140, 24), (100, 200), (100, 24), (60, 200), (60, 24), (30, 200), (30, 24), (30, 18), (0, 24), (0, 18), (0, 0)):
            if not any("too long" in error for error in check_target(self.db, whole, account, target["post_type"], options)["errors"]):
                break
            short, options = filled(post, target["options"], {**info, "title": cut("title", title), "game": cut("game", game)})
            options = {**options, "text": options.get("text") if options.get("text") is not None else short["text"], "title": options.get("title") or short["title"]}
        return options

    # ------------------------------------------------------------ connecting Twitch

    async def connect(self, client_id: str, secret: str) -> None:
        self.cancel()
        client_id = client_id.strip() or CLIENT_ID
        if not re.fullmatch(r"[a-z0-9]{20,50}", client_id):
            raise TwitchError("this is not a client ID of Twitch")
        code = await self.twitch.begin(client_id)
        self.code = {"code": code.get("user_code", ""), "url": code.get("verification_uri", ""), "error": ""}
        self._connecting = asyncio.create_task(self._finish(client_id, secret.strip(), code))

    async def _finish(self, client_id: str, secret: str, code: dict) -> None:
        try:
            done = await self.twitch.finish(client_id, secret, code)
            self.code = {} if done else {"code": "", "url": "", "error": "the code has expired, start again"}
        except TwitchError as error:
            self.code = {"code": "", "url": "", "error": str(error)}
        self._wake.set()
        self.bus.send("live")

    def cancel(self) -> None:
        if self._connecting:
            self._connecting.cancel()
        self._connecting, self.code = None, {}

    # ------------------------------------------------------------ for the web interface

    def public(self) -> dict:
        memory, account = self.memory, self.twitch.account
        shown = self._within(memory["shown"], FRESH)
        scripts = self.db.all("SELECT used_at FROM api_keys WHERE scope='live'")
        return {
            "twitch": {"connected": bool(account), "login": account.get("login", ""), "error": tr(self.twitch.error), "ready": bool(CLIENT_ID), **_code(self.code)},
            "scripts": len(scripts), "heard": bool(memory["obs"]["started"]) or any(key["used_at"] for key in scripts),
            "live": shown or self._obs_runs(memory["obs"]) and not self._needs_twitch(), "waiting": bool(memory["waiting"]),
            "note": tr(memory["note"]), "title": memory["info"].get("title", "") if shown else "", "fired": memory["fired"],
            "delay": self.setting("delay"), "again": self.setting("again"), "confirm": self.setting("confirm"),
            "posts": self.db.one("SELECT COUNT(*) AS n FROM posts WHERE status='live'")["n"], "sample": {key: tr(text) for key, text in SAMPLE.items()},
        }


def restored(db: Database, at: str) -> None:
    """The memory of an installation that was restored. Another one may have announced the stream that is running now, and what
    OBS said last is not true any more. A stream that starts from now on is news as usual."""
    memory = {key: value for key, value in db.setting("live_memory", {}).items() if key not in ("obs", "waiting")}
    db.set_setting("live_memory", {**memory, "restored": at})


def _code(code: dict) -> dict:
    return {"code": code.get("code", ""), "url": code.get("url", ""), "code_error": tr(code.get("error", ""))}


def script(address: str, key: str) -> str:
    """The script for OBS with address and key filled in."""
    text = SCRIPT.read_text().replace("@ADDRESS@", address).replace("@KEY@", key)
    for words in ("Tells Castwerk when your stream starts, so that your prepared posts go out.", "Address of Castwerk", "Key",
                  "Enter the address of Castwerk and the key in the settings of this script."):
        text = text.replace(f'"{words}"', f'"{tr(words)}"')
    return text


# ---------------------------------------------------------------- addresses


class LiveBody(BaseModel):
    state: Literal["started", "stopped"] = "started"
    at: int = Field(default=0, ge=0, lt=2**40)  # when it started, in seconds since 1970: the message may arrive late
    title: str = Field(default="", max_length=300)
    game: str = Field(default="", max_length=200)
    channel: str = Field(default="", max_length=100)
    link: str = Field(default="", max_length=2000, pattern=r"^(https?://\S+)?$")


class LiveSettings(BaseModel):
    delay: int | None = Field(default=None, ge=0, le=30)
    again: int | None = Field(default=None, ge=1, le=24)
    confirm: bool | None = None  # a start in OBS only counts once Twitch shows it too


class NowBody(BaseModel):
    posts: list[int] = Field(max_length=1000)  # the ones the user sees, other brands may have posts of their own


class TwitchBody(BaseModel):
    client_id: str = Field(default="", max_length=100)
    client_secret: str = Field(default="", max_length=200)


class ScriptBody(BaseModel):
    # It ends up between quotes in the script, so nothing but an address may pass.
    address: Annotated[str, Field(max_length=200, pattern=r"^https?://[A-Za-z0-9.:\[\]-]+$")]


def routes(watcher: Watcher) -> APIRouter:
    router = APIRouter()

    async def ask(job: Callable) -> dict:
        try:
            await job()
        except TwitchError as error:
            raise HTTPException(502, str(error)) from error
        watcher.bus.send("live")
        return watcher.public()

    @router.get("/api/live")
    async def state():
        return watcher.public()

    @router.post("/api/live")
    async def report(body: LiveBody, request: Request):
        """For OBS, a Stream Deck or a script of your own."""
        if body.state == "stopped":
            watcher.stopped(body.at)
            return {"new": False}
        # Whoever finds the key in the script for OBS must not be able to put words into a post.
        words = {} if getattr(request.state, "scope", "") == "live" else body.model_dump(include=set(HOLES))
        return {"new": watcher.announced({key: value for key, value in words.items() if value}, body.at)}

    @router.post("/api/live/now")
    async def now(body: NowBody):
        """Send posts that wait for the stream right now, whatever Castwerk knows about it."""
        return {"posts": await watcher.now(body.posts)}

    @router.put("/api/live")
    async def settings(body: LiveSettings):
        for key, value in body.model_dump(exclude_none=True).items():
            watcher.db.set_setting(f"live_{key}", value)
        return watcher.public()

    @router.post("/api/live/twitch")
    async def connect(body: TwitchBody):
        return await ask(lambda: watcher.connect(body.client_id, body.client_secret))

    @router.delete("/api/live/twitch")
    async def disconnect():
        watcher.cancel()
        watcher.twitch.forget()
        watcher.bus.send("live")
        return watcher.public()

    @router.post("/api/live/script")
    async def obs_script(body: ScriptBody):
        _, key = watcher.keys.create("OBS", scope="live")
        watcher.bus.send("keys")
        return {"name": SCRIPT.name, "content": script(body.address, key)}

    return router
