"""Password hashing, login sessions and encryption of stored credentials."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from datetime import timedelta
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from . import clock
from .db import Database

SESSION_DAYS = 30
SCRYPT = {"n": 2**15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024}


class Vault:
    """Encrypts tokens and passwords before they reach the database.

    The key sits next to the database, so this protects a leaked database or a careless backup of it,
    not a copy of the whole data directory. Set CASTWERK_SECRET_KEY to keep the key elsewhere.
    """

    def __init__(self, data_dir: Path) -> None:
        key = os.environ.get("CASTWERK_SECRET_KEY", "").encode()
        if not key:
            path = data_dir / "secret.key"
            if not path.exists():
                handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(handle, "wb") as file:
                    file.write(Fernet.generate_key())
            key = path.read_bytes().strip()
        self._fernet = Fernet(key)

    def seal(self, values: dict) -> str:
        return self._fernet.encrypt(json.dumps(values).encode()).decode() if values else ""

    def open(self, token: str) -> dict:
        if not token:
            return {}
        try:
            return json.loads(self._fernet.decrypt(token.encode()))
        except InvalidToken as error:
            raise ValueError("stored credentials cannot be read: secret.key does not match this database") from error

    def hide(self, text: str, token: str) -> str:
        """Take the credentials of an account out of an unexpected error message, which may quote a whole address."""
        try:
            values = self.open(token).values()
        except ValueError:
            return text
        parts = {part for value in values for part in (value, *re.findall(r"[\w-]{16,}", value)) if len(part) >= 6}
        for part in sorted(parts, key=len, reverse=True):
            text = text.replace(part, "•••")
        return text


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}:{hashlib.scrypt(password.encode(), salt=salt, **SCRYPT).hex()}"


def check_password(password: str, stored: str) -> bool:
    salt, digest = stored.split(":")
    actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **SCRYPT)
    return hmac.compare_digest(actual, bytes.fromhex(digest))


class Sessions:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._attempts: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def create(self) -> str:
        token = secrets.token_urlsafe(32)
        now = clock.now()
        self.db.run("DELETE FROM sessions WHERE expires_at < ?", clock.iso(now))
        self.db.insert(
            "sessions",
            token_hash=self._hash(token),
            created_at=clock.iso(now),
            expires_at=clock.iso(now + timedelta(days=SESSION_DAYS)),
        )
        return token

    def valid(self, token: str | None) -> bool:
        if not token:
            return False
        row = self.db.one("SELECT expires_at FROM sessions WHERE token_hash=?", self._hash(token))
        return row is not None and row["expires_at"] > clock.iso(clock.now())

    def revoke(self, token: str) -> None:
        self.db.run("DELETE FROM sessions WHERE token_hash=?", self._hash(token))

    def revoke_all(self) -> None:
        self.db.run("DELETE FROM sessions")

    def attempt(self, client: str, limit: int = 8) -> bool:
        """Count a sign-in before its password is checked, so that parallel guesses count too. False = blocked."""
        with self._lock:
            since = time.monotonic() - 300
            self._attempts = {who: recent for who, times in self._attempts.items() if (recent := [at for at in times if at > since])}
            mine = self._attempts.setdefault(client, [])
            if len(mine) >= limit:
                return False
            mine.append(time.monotonic())
            return True

    def succeeded(self, client: str) -> None:
        with self._lock:
            self._attempts.pop(client, None)
