"""Keys for scripts. A key can write and follow posts, but it can never touch accounts, settings or the password."""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import timedelta

from . import clock
from .db import Database

PREFIX = "cwk_"

# Everything that is not listed here answers 403. A key that leaks can post, but it cannot take over the installation.
ALLOWED = (
    ("GET", r"/api/(platforms|brands|accounts|media|posts)"),
    ("GET", r"/api/media/\d+/(file|thumb)"),
    ("GET", r"/api/posts/\d+"),
    ("GET", r"/api/targets/\d+/log"),
    ("GET", r"/api/shots/[0-9a-f]+\.jpg"),
    ("POST", r"/api/(media|check|posts|live)"),
    ("POST", r"/api/posts/\d+/(move|duplicate)"),
    ("POST", r"/api/targets/\d+/(retry|cancel|confirm|rehearse|assist)"),
    ("PUT", r"/api/posts/\d+"),
    ("DELETE", r"/api/(posts|media)/\d+"),
)


def allowed(method: str, path: str, scope: str = "") -> bool:
    if scope == "live":
        return (method, path) == ("POST", "/api/live")
    return any(method in (verb, "HEAD" if verb == "GET" else verb) and re.fullmatch(pattern, path) for verb, pattern in ALLOWED)


def bearer(header: str | None) -> str | None:
    """The key in an Authorization header, or None when the request uses no key at all."""
    scheme, _, token = (header or "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else None


class ApiKeys:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def revoke_all(self) -> None:
        self.db.run("DELETE FROM api_keys")

    def create(self, name: str, scope: str = "") -> tuple[int, str]:
        """The key itself is returned once and never stored."""
        token = PREFIX + secrets.token_urlsafe(32)
        key_id = self.db.insert("api_keys", name=name, token_hash=self._hash(token), ending=token[-4:], scope=scope, created_at=clock.iso(clock.now()))
        return key_id, token

    def all(self) -> list[dict]:
        return self.db.all("SELECT id, name, ending, scope, created_at, used_at FROM api_keys ORDER BY id")

    def scope(self, token: str) -> str | None:
        """What a key may do: '' for everything that scripts can do, or 'live'. None: it does not exist."""
        if not token.startswith(PREFIX):
            return None
        row = self.db.one("SELECT id, used_at, scope FROM api_keys WHERE token_hash=?", self._hash(token))
        if row is None:
            return None
        now = clock.now()
        if not row["used_at"] or row["used_at"] < clock.iso(now - timedelta(minutes=1)):  # not a write for every single request
            self.db.update("api_keys", row["id"], used_at=clock.iso(now))
        return row["scope"]

    def revoke(self, key_id: int) -> None:
        self.db.run("DELETE FROM api_keys WHERE id=?", key_id)
