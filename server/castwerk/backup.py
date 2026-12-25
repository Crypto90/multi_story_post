"""Backup and restore of the whole installation as one encrypted file.

Whoever opens the file can use all accounts, because the browser profiles hold signed-in sessions. So there is no backup without
a password, and it is always the one of the web interface.

The file starts with a head: magic, version, the scrypt numbers, the salt and a check of the password. Pieces of 1 MB follow, each
sealed with AES-GCM. The nonce counts them and marks the last one, so a piece that was changed, moved or cut off is noticed.
Inside is a tar stream: manifest.json, files.json with the sizes of all others, the database, the key, the profiles, the media.

Restoring unpacks into a new folder and touches nothing else. A second request decides that it takes the place of everything, and
only the next start does it, see finish_restore(). Without that decision, what was unpacked is deleted.
"""

from __future__ import annotations

import argparse
import asyncio
import errno
import fcntl
import getpass
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import shutil
import signal
import sqlite3
import struct
import sys
import tarfile
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.requests import ClientDisconnect

from . import __version__, clock, live
from .config import Config
from .db import SCHEMA, Database
from .keys import bearer
from .publisher import SETTINGS
from .vault import check_password

LOG = logging.getLogger("castwerk")
PIECE = 1024 * 1024
TAG = 16
HEAD = struct.Struct(">8sBBBB16s16s")  # magic, version, scrypt (log2 of n, r, p), salt, check of the password
MAGIC, FORMAT, SCRYPT = b"CASTWERK", 1, (17, 8, 1)
SPARE = 200 * PIECE  # disk space that stays free for the running installation
LIFE = 120  # seconds until an address for a download expires
PATIENCE = 300  # seconds that an unpacked backup waits for the decision to put it in place
SILENCE = 60  # seconds without a single byte, then the other side of an upload is gone
WRONG = 5  # passwords in five minutes

# What makes up an installation. The last two are folders. Screenshots and converted files are not worth their space.
STATE = ("castwerk.db", "castwerk.db-wal", "castwerk.db-shm", "secret.key", "selectors.json", "media", "profiles")
EXPECTED = re.compile(r"castwerk\.db|secret\.key|selectors\.json|media/\w[\w.-]*|profiles/\d+(/[^/\0]+)+")
MAKING, UNPACKING, READY, MOVING, BEFORE = "backup-part-", "restore-part-", "restore-ready", "restore-moving", "before-restore"
ORDER = "restore.json"  # in the folder of a restore: what the next start has to know about it
# Chromium makes these again by itself. The links name a process of this computer.
SKIPPED = {
    "Cache", "Code Cache", "GPUCache", "GPUPersistentCache", "CacheStorage", "ShaderCache", "GrShaderCache", "GraphiteDawnCache", "DawnCache",
    "DawnGraphiteCache", "DawnWebGPUCache", "component_crx_cache", "extensions_crx_cache", "OptGuideOnDeviceModel", "BrowserMetrics", "Crashpad",
    "SingletonLock", "SingletonCookie", "SingletonSocket", "DevToolsActivePort",
}


class BackupError(Exception):
    """The message is shown to the user."""

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.status = status


def _damaged() -> BackupError:
    return BackupError("This backup is damaged or incomplete. Nothing was changed. Try another copy of the file.")


# ---------------------------------------------------------------- the sealed file


def _keys(password: str, numbers: tuple[int, int, int], salt: bytes) -> tuple[bytes, bytes]:
    """The key of the file, and what its head holds to recognize the password."""
    log_n, r, p = numbers
    made = hashlib.scrypt(password.encode(), salt=salt, n=2**log_n, r=r, p=p, maxmem=300 * PIECE, dklen=32 + TAG)
    return made[:32], made[32:]


def new_head(password: str) -> tuple[bytes, bytes]:
    salt = secrets.token_bytes(16)
    key, check = _keys(password, SCRYPT, salt)
    return key, HEAD.pack(MAGIC, FORMAT, *SCRYPT, salt, check)


def _nonce(number: int, last: bool) -> bytes:
    return number.to_bytes(11, "big") + bytes([last])  # never the same twice, because every file has a key of its own


def seal(pieces: Iterable[bytes], key: bytes, head: bytes) -> Iterator[bytes]:
    yield head
    box, number, waiting = AESGCM(key), 0, bytearray()
    for piece in pieces:
        waiting += piece
        while len(waiting) > PIECE:  # a full piece may still be the last one
            yield box.encrypt(_nonce(number, False), bytes(waiting[:PIECE]), head)
            del waiting[:PIECE]
            number += 1
    yield box.encrypt(_nonce(number, True), bytes(waiting), head)


def _sealed_size(plain: int) -> int:
    return HEAD.size + plain + TAG * max(1, -(-plain // PIECE))


class Opened:
    """Reads a backup from start to end. ``pull`` gives the next bytes of the file, b"" at its end."""

    def __init__(self, pull: Callable[[], bytes], password: str) -> None:
        self._pull, self._raw, self._plain = pull, bytearray(), bytearray()
        self._number, self._ended = 0, False
        self._collect(HEAD.size)
        if len(self._raw) < HEAD.size or not self._raw.startswith(MAGIC):
            raise BackupError("This file is not a backup of Castwerk.")
        self._head = bytes(self._raw[: HEAD.size])
        del self._raw[: HEAD.size]
        _, version, log_n, r, p, salt, check = HEAD.unpack(self._head)
        if version > FORMAT:
            raise _newer()
        if not (1 <= log_n <= 20 and r and p == 1 and 128 * r * 2**log_n <= 256 * PIECE):  # a foreign file must not eat all memory
            raise _damaged()
        key, expected = _keys(password, (log_n, r, p), salt)
        if not hmac.compare_digest(check, expected):
            raise BackupError("This password does not open the backup. Use the one Castwerk had when the backup was made.", 403)
        self._box = AESGCM(key)

    def _collect(self, size: int) -> None:
        while len(self._raw) < size and (more := self._pull()):
            self._raw += more

    def _open_next(self) -> bytes:
        """The next piece. What was read before it is not trusted until finish() has seen the last one."""
        full = PIECE + TAG
        self._collect(full + 1)
        last = len(self._raw) <= full
        try:
            plain = self._box.decrypt(_nonce(self._number, last), bytes(self._raw[:full]), self._head)
        except InvalidTag as error:
            raise _damaged() from error
        del self._raw[:full]
        self._number, self._ended = self._number + 1, last
        return plain

    def read(self, size: int) -> bytes:
        while len(self._plain) < size and not self._ended:
            self._plain += self._open_next()
        part = bytes(self._plain[:size])
        del self._plain[:size]
        return part

    def content(self, size: int) -> Iterator[bytes]:
        """The content of a file in the tar stream, which is filled up to whole blocks."""
        for left in range(size, 0, -PIECE):
            part = self.read(min(left, PIECE))
            if len(part) < min(left, PIECE):
                raise _damaged()
            yield part
        self.read(-size % tarfile.BLOCKSIZE)

    def finish(self) -> None:
        while not self._ended:
            self._open_next()


def _newer() -> BackupError:
    return BackupError("This backup comes from a newer version of Castwerk. Update Castwerk first, then restore it.")


# ---------------------------------------------------------------- making a backup


def _key_of(config: Config) -> bytes:
    return os.environ.get("CASTWERK_SECRET_KEY", "").encode() or (config.data_dir / "secret.key").read_bytes().strip()


def _profile_files(config: Config) -> Iterator[Path]:
    for profile in config.profiles_dir.iterdir():
        if not profile.name.isdecimal():
            continue
        for place, folders, files in os.walk(profile):
            folders[:] = [name for name in folders if name not in SKIPPED]
            yield from (path for name in files if name not in SKIPPED and (path := Path(place, name)).is_file() and not path.is_symlink())


def _size(files: Iterable[Path]) -> int:
    total = 0
    for file in files:
        try:
            total += file.lstat().st_size
        except FileNotFoundError:
            pass  # a running browser deletes files all the time
    return total


def _live_size(config: Config, db: Database) -> int:
    """How much a backup without pictures and videos needs."""
    pages = db.one("SELECT page_count * page_size AS size FROM pragma_page_count, pragma_page_size")
    return pages["size"] + _size(_profile_files(config))


def _gigabytes(size: int) -> str:
    return f"{max(size / 1e9, 0.1):.1f} GB"


def _about(before: Path) -> dict:
    """What is in the state that is kept, so that nobody has to guess whether it is the one they need."""
    counts = {"accounts": 0, "posts": 0}
    with suppress(sqlite3.Error), closing(sqlite3.connect(f"file:{before / 'castwerk.db'}?mode=ro", uri=True)) as kept:
        counts = {table: kept.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in counts}
    return {"size": _size(path for path in before.rglob("*") if path.is_file()), **counts}


def _need_space(folder: Path, size: int) -> None:
    free = shutil.disk_usage(folder).free
    if free < size + SPARE:
        raise BackupError(f"There is not enough disk space. {_gigabytes(size + SPARE)} are needed, {_gigabytes(free)} are free.", 507)


def _copy_database(source: Path, target: Path) -> None:
    with closing(sqlite3.connect(source, timeout=30)) as live, closing(sqlite3.connect(target, isolation_level=None)) as copy:
        live.backup(copy)
        copy.execute("PRAGMA journal_mode=DELETE")
        # Whoever restores signs in again and makes new keys for scripts. The screenshots stay behind.
        copy.executescript(
            "DELETE FROM sessions; DELETE FROM api_keys; UPDATE targets SET shot=''; UPDATE log SET shot=''; UPDATE checks SET shot=''; VACUUM;"
        )


def _copy_state(config: Config, db: Database, folder: Path) -> None:
    """Copies of what changes while Castwerk works. No browser may run meanwhile, or the sign-ins may be half written."""
    _need_space(config.data_dir, _live_size(config, db))
    folder.mkdir(mode=0o700)
    (folder / "profiles").mkdir()
    _copy_database(config.db_path, folder / "castwerk.db")
    for file in _profile_files(config):
        target = folder / file.relative_to(config.data_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copyfile(file, target)
        except FileNotFoundError:
            pass  # the account was deleted a moment ago


Entry = tuple[str, int, Path | bytes]


def _entries(config: Config, folder: Path, media: bool) -> list[Entry]:
    """Everything that goes into the backup, in this order."""
    with closing(sqlite3.connect(folder / "castwerk.db")) as con:
        names = [name for (name,) in con.execute("SELECT file FROM media ORDER BY id")] if media else []
        schema, accounts, posts = con.execute(
            "SELECT (SELECT user_version FROM pragma_user_version), (SELECT COUNT(*) FROM accounts), (SELECT COUNT(*) FROM posts)"
        ).fetchone()
    found: list[Entry] = [("castwerk.db", (folder / "castwerk.db").stat().st_size, folder / "castwerk.db")]
    texts = [("secret.key", _key_of(config))]
    if (config.data_dir / "selectors.json").is_file():
        texts.append(("selectors.json", (config.data_dir / "selectors.json").read_bytes()))
    found += [(name, len(text), text) for name, text in texts]
    found += [(str(file.relative_to(folder)), file.stat().st_size, file) for file in sorted((folder / "profiles").rglob("*")) if file.is_file()]
    found += [(f"media/{name}", file.stat().st_size, file) for name in names if (file := config.media_dir / name).is_file()]
    manifest = {
        "made_at": clock.iso(clock.now()), "castwerk": __version__, "schema": schema, "media": media, "accounts": accounts, "posts": posts,
        "size": sum(size for _, size, _ in found),
    }
    lists = (("manifest.json", manifest), ("files.json", {name: size for name, size, _ in found}))
    return [*((name, len(text), text) for name, value in lists if (text := json.dumps(value).encode())), *found]


def _header(name: str, size: int) -> bytes:
    info = tarfile.TarInfo(name)
    info.size, info.mode = size, 0o600
    return info.tobuf(tarfile.GNU_FORMAT, "utf-8", "surrogateescape")


def _tar_size(entries: list[Entry]) -> int:
    return sum(len(_header(name, size)) + size + -size % tarfile.BLOCKSIZE for name, size, _ in entries) + 2 * tarfile.BLOCKSIZE


def _tar(entries: list[Entry]) -> Iterator[bytes]:
    """Always exactly as long as _tar_size() says, so that the browser can show how far the download is."""
    left = _tar_size(entries)
    for entry in entries:
        for piece in _member(*entry):
            left -= len(piece)
            yield piece
    while left:
        yield bytes(min(left, PIECE))
        left -= min(left, PIECE)


def _member(name: str, size: int, source: Path | bytes) -> Iterator[bytes]:
    try:
        file = io.BytesIO(source) if isinstance(source, bytes) else source.open("rb")
    except FileNotFoundError:  # deleted from the media library while the others were downloaded
        yield _header(name, 0)
        return
    with file:
        yield _header(name, size)
        left = size
        while left:
            piece = file.read(min(left, PIECE))
            if not piece:
                raise OSError(f"{name} has become shorter")
            left -= len(piece)
            yield piece
        yield bytes(-size % tarfile.BLOCKSIZE)


@dataclass
class Prepared:
    """A backup that waits for its download. The password itself is not kept."""

    folder: Path  # the copies
    name: str
    entries: list[Entry]
    key: bytes
    head: bytes
    session: str | None
    timer: asyncio.TimerHandle | None = None

    def forget(self) -> None:
        if self.timer:
            self.timer.cancel()
        asyncio.get_running_loop().run_in_executor(None, shutil.rmtree, self.folder, True)


class Download(StreamingResponse):
    def __init__(self, made: Prepared) -> None:
        self.made = made
        super().__init__(
            seal(_tar(made.entries), made.key, made.head), media_type="application/octet-stream",
            headers={
                "Content-Length": str(_sealed_size(_tar_size(made.entries))), "Content-Disposition": f'attachment; filename="{made.name}"',
                "Cache-Control": "no-store", "X-Accel-Buffering": "no",
            },
        )

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:  # also when the download is stopped in the middle
            self.made.forget()


def _still_open(profile: Path) -> bool:
    """A window that was just closed needs some seconds to save its cookies. Chromium leaves a link that names its process."""
    try:
        process = int(os.readlink(profile / "SingletonLock").rpartition("-")[2])
        return b"--user-data-dir=" + os.fsencode(profile) in Path(f"/proc/{process}/cmdline").read_bytes().split(b"\0")
    except (OSError, ValueError):
        return False


# ---------------------------------------------------------------- unpacking and checking


def _next_file(source: Opened) -> tuple[str, int] | None:
    """Name and size of the next file in the tar stream. Understands only what _header() writes: no links, folders or devices."""
    long = b""
    while (block := source.read(tarfile.BLOCKSIZE)) != bytes(tarfile.BLOCKSIZE):
        info = tarfile.TarInfo.frombuf(block, "utf-8", "surrogateescape")
        if info.type == tarfile.REGTYPE:
            return long.rstrip(b"\0").decode("utf-8", "surrogateescape") or info.name, info.size
        if info.type != tarfile.GNUTYPE_LONGNAME or info.size > 10_000:
            raise _damaged()
        long = b"".join(source.content(info.size))  # the name of the file that follows
    return None


def _json(source: Opened, name: str, limit: int) -> dict:
    found = _next_file(source)
    if found is None or found[0] != name or found[1] > limit:
        raise _damaged()
    value = json.loads(b"".join(source.content(found[1])))
    if not isinstance(value, dict):
        raise _damaged()
    return value


def _manifest(source: Opened, folder: Path) -> dict:
    """What the backup says about itself. Everything that would fail later anyway is refused here, before the long part."""
    manifest = _json(source, "manifest.json", PIECE // 2)
    if manifest["schema"] > len(SCHEMA):
        raise _newer()
    clock.parse(manifest["made_at"])
    _need_space(folder, manifest["size"])
    return manifest


@contextmanager
def _explained() -> Iterator[None]:
    """Turns what goes wrong with a backup into a sentence for the user."""
    try:
        yield
    except (tarfile.TarError, sqlite3.Error, ValueError, KeyError, TypeError) as error:
        raise _damaged() from error
    except OSError as error:
        if error.errno == errno.ENOSPC:
            raise BackupError("The disk is full. Nothing was changed.", 507) from error
        raise BackupError(f"The backup could not be unpacked: {error.strerror or error}", 507) from error


def look(start: bytes, password: str, folder: Path) -> dict:
    """The manifest alone. The first piece of the file is enough for it."""
    parts = iter([start])
    with _explained():
        return _manifest(Opened(lambda: next(parts, b""), password), folder)


def unpack(source: Opened, folder: Path) -> dict:
    """Write the content of a backup into an empty folder and check all of it. Returns the manifest."""
    with _explained():
        manifest = _manifest(source, folder)
        sizes = _json(source, "files.json", 200 * PIECE)
        if not {"castwerk.db", "secret.key"} <= sizes.keys() or not all(map(_harmless, sizes)) or sum(sizes.values()) != manifest["size"]:
            raise _damaged()
        while found := _next_file(source):
            _write(source, *found, sizes, folder)
        source.finish()
        if sizes:  # files that never came
            raise _damaged()
        _check_content(folder)
    return manifest


def _harmless(name: str) -> bool:
    return bool(EXPECTED.fullmatch(name)) and not {".", ".."} & set(name.split("/"))


def _write(source: Opened, name: str, size: int, sizes: dict[str, int], folder: Path) -> None:
    expected = sizes.pop(name)  # a KeyError for everything that is not on the list, or comes twice
    if size == 0 and expected and name.startswith("media/"):
        return  # it was deleted while the backup was made
    if size != expected:
        raise _damaged()
    target = folder / name
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as out:
        out.writelines(source.content(size))


def _check_content(folder: Path) -> None:
    Fernet((folder / "secret.key").read_bytes().strip())  # a ValueError if it is no key. Castwerk could not start with it
    with closing(sqlite3.connect(folder / "castwerk.db")) as con:
        if con.execute("PRAGMA user_version").fetchone()[0] > len(SCHEMA):
            raise _newer()
        # Without a password, the first visitor could take over everything.
        if con.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or not con.execute("SELECT 1 FROM settings WHERE key='password'").fetchone():
            raise _damaged()


def _fit(config: Config, folder: Path) -> None:
    """Make the unpacked backup fit this installation. This also upgrades the database of an older version, while nothing is lost if that fails."""
    for name in ("media", "profiles"):
        (folder / name).mkdir(exist_ok=True)
    with closing(Database(folder / "castwerk.db")) as db, db.transaction():
        if own := os.environ.get("CASTWERK_SECRET_KEY", "").encode():
            _seal_anew(db, Fernet((folder / "secret.key").read_bytes().strip()), Fernet(own))
        for item in db.all("SELECT id, file, size FROM media"):
            if not _harmless(f"media/{item['file']}") or not _there(folder / "media", config.media_dir, item):
                db.run("DELETE FROM media WHERE id=?", item["id"])  # like a file that was deleted from the library
    if own:
        (folder / "secret.key").unlink()  # the key of this installation is kept elsewhere


def _seal_anew(db: Database, old: Fernet, new: Fernet) -> None:
    """The stored credentials for the key of this installation, wherever in the settings and accounts they are."""

    def change(found: re.Match) -> str:
        try:
            return new.encrypt(old.decrypt(found[0].encode())).decode()
        except InvalidToken:
            return found[0]  # it only looks like one

    for table, key, column in (("accounts", "id", "secrets"), ("settings", "key", "value")):
        for row in db.all(f"SELECT {key} AS at, {column} AS text FROM {table}"):
            db.run(f"UPDATE {table} SET {column}=? WHERE {key}=?", re.sub(r"gAAAAA[\w-]{60,}=*", change, row["text"]), row["at"])


def _there(new: Path, current: Path, item: dict) -> bool:
    """A backup without pictures and videos finds them again on the same computer. Their names are random, so equal names mean equal files."""
    name = item["file"]
    if (new / name).is_file():
        return True
    if not (current / name).is_file() or (current / name).stat().st_size != item["size"]:
        return False
    try:
        os.link(current / name, new / name)  # takes no space
    except OSError:
        shutil.copyfile(current / name, new / name)
    return True


# ---------------------------------------------------------------- putting it in place


@contextmanager
def _alone(config: Config) -> Iterator[bool]:
    """Whether no other Castwerk uses this data directory, see the lifespan in app.py."""
    with (config.run_dir / "lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        except OSError:
            pass  # a file system without locks
        yield True


def _order(folder: Path, made_at: str | None, fresh: bool = False) -> None:
    """``made_at`` is empty when the old state comes back. ``fresh``: there is no old state worth keeping."""
    folder.mkdir(exist_ok=True)
    (folder / ORDER).write_text(json.dumps({"installation": secrets.token_hex(8), "made_at": made_at, "fresh": fresh}))
    os.sync()  # after a power cut, the renames must not be all that is left


def _sweep(data: Path, name: str = UNPACKING) -> None:
    for leftover in data.glob(f"{name}*"):
        shutil.rmtree(leftover, ignore_errors=True)


def _discard(folder: Path) -> None:
    """Delete a folder at once. If that is interrupted, no half of it remains under its name, and the next start sweeps up the rest."""
    gone = folder.with_name(f"{UNPACKING}{secrets.token_hex(8)}")
    folder.rename(gone)
    shutil.rmtree(gone, ignore_errors=True)


def finish_restore(config: Config) -> None:
    """Put a restored backup in place, or the old state again. Runs at the start, before the database is opened.

    Several renames cannot happen at once, but the name of the folder says how far they got: as long as it is READY, the old
    files move into it, and as soon as it is MOVING, the new ones move out. After an interruption, the next start goes on.
    """
    ready, moving = config.data_dir / READY, config.data_dir / MOVING
    with _alone(config) as alone:
        if not alone:
            if ready.exists() or moving.exists():
                raise RuntimeError(f"another Castwerk is already running with {config.data_dir}")
            return
        _sweep(config.data_dir, MAKING)
        _sweep(config.data_dir, UNPACKING)
        if ready.exists():
            if not (ready / "new").exists():  # the way back, see go_back()
                (config.data_dir / BEFORE).rename(ready / "new")
            _move_old(config.data_dir, ready)
        if moving.exists():
            _move_new(config.data_dir, moving)


def _move_old(data: Path, ready: Path) -> None:
    (ready / "old").mkdir(exist_ok=True)
    for name in STATE:
        # Config makes empty folders at every start. After an interruption they are no old state.
        if os.path.lexists(data / name) and not os.path.lexists(ready / "old" / name):
            (data / name).rename(ready / "old" / name)
    ready.rename(data / MOVING)


def _move_new(data: Path, moving: Path) -> None:
    order = json.loads((moving / ORDER).read_text())
    for name in STATE:
        if (moving / "new" / name).exists():
            (moving / "new" / name).replace(data / name)
    _calm(data / "castwerk.db", order["installation"], order["made_at"])
    if (moving / "old").exists() and not order["fresh"]:
        shutil.rmtree(data / BEFORE, ignore_errors=True)
        (moving / "old").rename(data / BEFORE)
    _discard(moving)
    LOG.warning("Castwerk was restored and is paused until you end the pause.")


def _calm(database: Path, installation: str, made_at: str | None) -> None:
    """More may have been posted than this database knows, so nothing goes out by itself."""
    now = clock.iso(clock.now())
    with closing(Database(database)) as db, db.transaction():
        if db.setting("installation") == installation:
            return  # done before the interruption
        db.set_setting("installation", installation)  # so every browser forgets what it kept of the other state
        db.run("DELETE FROM sessions")
        db.set_setting("pause", True)
        db.run("UPDATE targets SET status=resume, resume='' WHERE status='running' AND resume<>''")  # only a rehearsal or a fill-in
        rows = db.all("SELECT id, status, committed_at FROM targets WHERE status='running' OR status='queued' AND due_at <= ?", now)
        for row in rows:
            if row["status"] == "running" and row["committed_at"]:
                state, error = "uncertain", "The backup was made while this post was being sent"
                hint = "Look at the account: if the post is online, mark it as posted. Otherwise post it again."
            else:
                state, error = "missed", "The time of this post had passed already when Castwerk was restored"
                hint = "It may be online already. Look at the account before you publish it again."
            db.update("targets", row["id"], status=state, error=error, hint=hint, finished_at=now)
            db.insert("log", target_id=row["id"], at=now, level="warning", message=error)
        live.restored(db, now)
        db.set_setting("restored", {"made_at": made_at, "missed": len(rows)})  # shown until the pause ends for the first time


# ---------------------------------------------------------------- the web interface


class BackupBody(BaseModel):
    password: str = Field(min_length=1, max_length=500)
    media: bool = True


class RestoreBody(BaseModel):
    token: str = Field(min_length=1, max_length=100)


class Upload:
    """A backup on its way in, or unpacked and waiting for the decision. A worker thread reads it as fast as the disk takes it,
    so it never needs its space twice."""

    def __init__(self, request: Request, session: str | None) -> None:
        self.session, self.token, self.folder = session, "", None  # the last two as soon as it is complete
        self._loop, self._stream = asyncio.get_running_loop(), aiter(request.stream())
        self.replaced = self._loop.create_future()

    async def _next(self) -> bytes:
        """The next bytes, b"" at the end. A phone that loses its Wi-Fi does not say goodbye, so this must not wait for ever."""
        if not self.replaced.done():
            coming = asyncio.ensure_future(anext(self._stream, b""))
            await asyncio.wait((coming, self.replaced), timeout=SILENCE, return_when=asyncio.FIRST_COMPLETED)
            if coming.done():
                return coming.result()
            coming.cancel()
        if self.replaced.done():
            raise BackupError("A newer upload has taken the place of this one.", 409)
        raise BackupError("Nothing has arrived for a minute, so the upload was given up. Nothing was changed. Try it again.", 408)

    def pull(self) -> bytes:
        return asyncio.run_coroutine_threadsafe(self._next(), self._loop).result()


def in_container() -> bool:
    return any(Path(mark).exists() for mark in ("/.dockerenv", "/run/.containerenv")) or "KUBERNETES_SERVICE_HOST" in os.environ


def end_process() -> None:
    os.kill(os.getpid(), signal.SIGTERM)


async def _restart(publisher) -> None:
    """The container starts Castwerk again. A post that is being sent right now may finish first."""
    for _ in range(600):
        if not publisher._running:
            break
        await asyncio.sleep(1)
    end_process()


def routes(config: Config, db: Database, publisher, browsers, sessions, client: Callable, cookie: str, local_name: Callable) -> APIRouter:
    router = APIRouter()
    prepared: dict[str, Prepared] = {}
    making, unpacking = asyncio.Lock(), asyncio.Lock()
    upload: Upload | None = None  # there is only one, and only the session it belongs to may replace it
    done: list[bool] = []  # not empty: another state waits for the restart

    def drop(token: str) -> None:
        if made := prepared.pop(token, None):
            made.forget()

    def busy() -> str:
        """Why the profiles cannot be copied right now."""
        if publisher._running:
            return "Castwerk is publishing a post right now. Make the backup when it is done."
        for account_id, session in browsers.sessions.items():
            if session.alive:
                name = (db.one("SELECT label FROM accounts WHERE id=?", account_id) or {"label": account_id})["label"]
                if browsers.lock(account_id).locked():
                    return f"Castwerk is using the browser of “{name}” right now. Make the backup when it is done."
                return f"The browser window of “{name}” is open. Close it on the page Accounts, then make the backup."
        if any(map(_still_open, config.profiles_dir.iterdir())):
            return "A browser window is still closing. Try again in a few seconds."
        return ""

    async def copy_state(folder: Path) -> None:
        if reason := busy():
            raise BackupError(reason, 409)
        async with browsers._starting:  # whoever needs a browser waits here, the publisher too
            if reason := busy():
                raise BackupError(reason, 409)
            await asyncio.to_thread(_copy_state, config, db, folder)

    async def prepare(body: BackupBody, session: str | None) -> tuple[str, Prepared]:
        for token in list(prepared):
            drop(token)  # nobody has fetched it
        token = secrets.token_urlsafe(24)
        folder = config.data_dir / f"{MAKING}{secrets.token_hex(8)}"
        try:
            await copy_state(folder)
            entries = await asyncio.to_thread(_entries, config, folder, body.media)
            key, head = await asyncio.to_thread(new_head, body.password)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        today = clock.now().astimezone(clock.zone(db.setting("timezone", SETTINGS["timezone"])))
        prepared[token] = Prepared(folder, f"castwerk-{today:%Y-%m-%d}.castwerk", entries, key, head, session)
        prepared[token].timer = asyncio.get_running_loop().call_later(LIFE, drop, token)
        return token, prepared[token]

    @router.get("/api/backup")
    def overview():
        before = config.data_dir / BEFORE
        return {
            "size": _live_size(config, db), "media": db.one("SELECT COALESCE(SUM(size), 0) AS n FROM media")["n"],
            "before": _about(before) if before.exists() else None,
            "restored": db.setting("restored"),
        }

    @router.post("/api/backup")
    async def make(body: BackupBody, request: Request):
        who = client(request)
        # Stricter than the sign-in, because this password opens everything at once.
        if not sessions.attempt(who, WRONG):
            raise HTTPException(429, "too many attempts, wait five minutes")
        if not await asyncio.to_thread(check_password, body.password, db.setting("password")):
            raise HTTPException(403, "the password is wrong")
        sessions.succeeded(who)
        if len(body.password) < 10:  # CASTWERK_PASSWORD may be shorter. Here wrong attempts are counted, for a file nobody counts them
            raise HTTPException(422, "Your password is too short to protect a file with all your sign-ins. First choose one with at least 10 characters.")
        if making.locked() or done:
            raise HTTPException(409, "Castwerk is busy with another backup. Try again in a moment.")
        async with making:
            try:
                token, made = await prepare(body, request.cookies.get(cookie))
            except BackupError as error:
                raise HTTPException(error.status, str(error)) from error
            except OSError as error:
                raise HTTPException(507, f"The backup could not be prepared: {error.strerror}") from error
        return {"address": f"/api/backup/{token}", "name": made.name, "size": _sealed_size(_tar_size(made.entries))}

    @router.get("/api/backup/{token}")
    async def download(token: str, request: Request):
        made = prepared.get(token)
        if made is None or made.session != request.cookies.get(cookie):
            raise HTTPException(404, "This download has expired. Make a new backup.")
        del prepared[token]
        made.timer.cancel()
        return Download(made)

    def swappable() -> None:
        """Raises while nothing can take the place of the present state."""
        if done:
            raise HTTPException(409, "Castwerk is about to restart with another state. Wait a moment, then sign in again.")
        if publisher._running:
            raise HTTPException(409, "Castwerk is publishing a post right now. Try again when it is done.")
        for name in ("media", "profiles"):
            if os.path.ismount(config.data_dir / name):
                raise HTTPException(409, f"The folder “{name}” is a drive of its own here, so Castwerk cannot swap it. The README shows how to open a backup by hand.")

    def swap(folder: Path) -> JSONResponse:
        """The point of no return: the next start puts this folder in place."""
        folder.rename(config.data_dir / READY)
        done.append(True)
        return JSONResponse({"restarts": in_container(), "keeps_password": bool(config.password)}, background=BackgroundTask(_restart, publisher))

    @router.post("/api/backup/before")
    async def go_back():
        """The state before the last restore again. What is here now is kept in its place."""
        swappable()
        if unpacking.locked():
            raise HTTPException(409, "A backup is being restored already.")
        if not (config.data_dir / BEFORE / "castwerk.db").is_file():
            raise HTTPException(404, "The kept state is not there any more.")
        folder = config.data_dir / f"{UNPACKING}{secrets.token_hex(8)}"
        async with unpacking:
            await asyncio.to_thread(_order, folder, None)
        return swap(folder)

    @router.delete("/api/backup/before")
    async def delete_before():
        if done or unpacking.locked():
            raise HTTPException(409, "A backup is being restored already.")
        if (config.data_dir / BEFORE).exists():
            async with unpacking:
                await asyncio.to_thread(_discard, config.data_dir / BEFORE)
        return {"ok": True}

    def may_restore(request: Request) -> bool:
        """Raises unless this visitor may replace everything. Returns whether the installation is still empty."""
        if bearer(request.headers.get("authorization")) is not None:
            raise HTTPException(403, "an API key cannot do this, use the web interface")
        if db.setting("password") is not None:
            if not sessions.valid(request.cookies.get(cookie)):
                raise HTTPException(401, "please sign in")
            return False
        if not local_name(request.headers.get("host", "")):  # the same rule as for the first password
            raise HTTPException(403, "to restore a backup here, open Castwerk with localhost or its IP address")
        return True

    def expire(old: Upload) -> None:
        nonlocal upload
        if upload is old:
            upload = None
        asyncio.get_running_loop().run_in_executor(None, shutil.rmtree, old.folder, True)

    @router.post("/api/restore")
    async def restore(request: Request, check: bool = False):
        """The body is the backup itself. It is only unpacked and checked, and the answer says what it holds. With ``check``, its first piece is enough."""
        nonlocal upload
        fresh = may_restore(request)
        try:
            password = unquote(request.headers.get("x-backup-password", ""), errors="strict")
        except UnicodeDecodeError as error:
            raise HTTPException(422, "the password of the backup is not readable") from error
        swappable()
        session, mine = request.cookies.get(cookie), None
        try:
            start = await _start_of(request) if check else b""
            if upload and upload.session != session:
                raise BackupError("Another browser is restoring a backup right now. If that was given up, try again in five minutes.", 409)
            if upload:
                upload.replaced.set_result(None)
            upload = mine = None if check else Upload(request, session)
            async with unpacking:  # the one before may need a moment to end
                await asyncio.to_thread(_sweep, config.data_dir)
                if mine is None:
                    return await asyncio.to_thread(look, start, password, config.data_dir)
                folder = config.data_dir / f"{UNPACKING}{secrets.token_hex(8)}"
                manifest = await asyncio.to_thread(_stage, config, folder, mine.pull, password, fresh)
                if fresh and db.setting("password") is not None:
                    await asyncio.to_thread(_sweep, config.data_dir)
                    raise BackupError("Somebody has chosen a password for this installation in the meantime. Sign in with it, then restore the backup.", 409)
            mine.folder, mine.token = folder, secrets.token_urlsafe(24)
            asyncio.get_running_loop().call_later(PATIENCE, expire, mine)
            return {**manifest, "token": mine.token}
        except BackupError as error:
            raise HTTPException(error.status, str(error)) from error
        except ClientDisconnect:
            return Response(status_code=400)  # nobody reads this
        finally:
            if mine and mine is upload and not mine.token:
                upload = None

    @router.post("/api/restore/now")
    async def put_in_place(body: RestoreBody, request: Request):
        may_restore(request)
        if done or not upload or not upload.token or body.token != upload.token or upload.session != request.cookies.get(cookie):
            raise HTTPException(404, "This backup is not waiting any more. Upload it again.")
        return swap(upload.folder)

    return router


async def _start_of(request: Request) -> bytes:
    start = bytearray()
    async for part in request.stream():
        start += part
        if len(start) > HEAD.size + PIECE + TAG:
            break
    return bytes(start)


def _stage(config: Config, folder: Path, pull: Callable[[], bytes], password: str, fresh: bool) -> dict:
    """Everything that can go wrong happens here, where the running installation is not touched yet. Returns the manifest."""
    folder.mkdir(mode=0o700)
    try:
        (folder / "new").mkdir()
        manifest = unpack(Opened(pull, password), folder / "new")
        with _explained():
            _fit(config, folder / "new")
            _order(folder, manifest["made_at"], fresh)
        return manifest
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


# ---------------------------------------------------------------- the command line


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m castwerk.backup", description="Open a backup by hand. The folder can be used as a data directory.")
    commands = parser.add_subparsers(dest="command", required=True)
    opening = commands.add_parser("open", help="unpack a backup into a new folder")
    opening.add_argument("file", type=Path)
    opening.add_argument("folder", type=Path)
    wanted = parser.parse_args()
    os.umask(0o077)
    try:
        open_by_hand(wanted.file, wanted.folder, getpass.getpass("Password of the backup: "))
    except (BackupError, OSError) as error:
        sys.exit(str(error))
    print(f"The backup is now in {wanted.folder}. Anyone who can read this folder can use your accounts.")


def open_by_hand(file: Path, folder: Path, password: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    if any(folder.iterdir()):
        raise BackupError(f"The folder {folder} is not empty. Choose a new one.")
    try:
        with file.open("rb") as source:
            manifest = unpack(Opened(lambda: source.read(PIECE), password), folder)
        _calm(folder / "castwerk.db", secrets.token_hex(8), manifest["made_at"])
    except BaseException:
        for part in folder.iterdir():
            shutil.rmtree(part) if part.is_dir() else part.unlink()
        raise


if __name__ == "__main__":
    main()
