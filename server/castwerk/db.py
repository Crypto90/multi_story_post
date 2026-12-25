"""SQLite storage. One file, one connection, short statements: enough for a home server."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SCHEMA = [
    """
    CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, created_at TEXT NOT NULL, expires_at TEXT NOT NULL);
    CREATE TABLE brands (
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, color TEXT NOT NULL DEFAULT '#ff6a3d', created_at TEXT NOT NULL);
    CREATE TABLE accounts (
        id INTEGER PRIMARY KEY,
        brand_id INTEGER NOT NULL REFERENCES brands(id) ON DELETE CASCADE,
        platform TEXT NOT NULL,
        label TEXT NOT NULL,
        handle TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'new',
        status_note TEXT NOT NULL DEFAULT '',
        options TEXT NOT NULL DEFAULT '{}',
        secrets TEXT NOT NULL DEFAULT '',
        checked_at TEXT,
        created_at TEXT NOT NULL);
    CREATE TABLE media (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        file TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL,
        mime TEXT NOT NULL,
        width INTEGER NOT NULL DEFAULT 0,
        height INTEGER NOT NULL DEFAULT 0,
        duration REAL NOT NULL DEFAULT 0,
        size INTEGER NOT NULL DEFAULT 0,
        sha256 TEXT NOT NULL,
        has_audio INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL);
    CREATE TABLE posts (
        id INTEGER PRIMARY KEY,
        brand_id INTEGER NOT NULL REFERENCES brands(id) ON DELETE CASCADE,
        title TEXT NOT NULL DEFAULT '',
        text TEXT NOT NULL DEFAULT '',
        link TEXT NOT NULL DEFAULT '',
        media TEXT NOT NULL DEFAULT '[]',
        status TEXT NOT NULL DEFAULT 'draft',
        scheduled_at TEXT,
        timezone TEXT NOT NULL DEFAULT 'UTC',
        repeat TEXT NOT NULL DEFAULT '',
        repeat_day INTEGER NOT NULL DEFAULT 0,
        repeat_until TEXT,
        repeated INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL);
    CREATE INDEX posts_by_time ON posts(scheduled_at);
    CREATE TABLE targets (
        id INTEGER PRIMARY KEY,
        post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        post_type TEXT NOT NULL,
        options TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'draft',
        due_at TEXT,
        attempts INTEGER NOT NULL DEFAULT 0,
        committed_at TEXT,
        finished_at TEXT,
        url TEXT NOT NULL DEFAULT '',
        error TEXT NOT NULL DEFAULT '',
        hint TEXT NOT NULL DEFAULT '',
        shot TEXT NOT NULL DEFAULT '');
    CREATE INDEX targets_by_status ON targets(status, due_at);
    CREATE INDEX targets_by_post ON targets(post_id);
    CREATE TABLE log (
        id INTEGER PRIMARY KEY,
        target_id INTEGER NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
        at TEXT NOT NULL, level TEXT NOT NULL, message TEXT NOT NULL, shot TEXT NOT NULL DEFAULT '');
    CREATE INDEX log_by_target ON log(target_id);
    CREATE TABLE slots (
        id INTEGER PRIMARY KEY,
        brand_id INTEGER NOT NULL REFERENCES brands(id) ON DELETE CASCADE,
        weekday INTEGER NOT NULL, time TEXT NOT NULL, UNIQUE(brand_id, weekday, time));
    CREATE TABLE snippets (
        id INTEGER PRIMARY KEY,
        brand_id INTEGER NOT NULL REFERENCES brands(id) ON DELETE CASCADE,
        name TEXT NOT NULL, text TEXT NOT NULL);
    """,
    # The status a rehearsal or an assisted fill-in has to return to when the server stops in the middle.
    "ALTER TABLE targets ADD COLUMN resume TEXT NOT NULL DEFAULT '';",
    """
    CREATE TABLE api_keys (
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE, ending TEXT NOT NULL,
        created_at TEXT NOT NULL, used_at TEXT);
    -- Chosen by a script, so that sending the same request twice makes one post.
    ALTER TABLE posts ADD COLUMN request_key TEXT;
    CREATE UNIQUE INDEX posts_by_request ON posts(request_key);
    """,
    """
    -- AUTOINCREMENT: the number of a deleted file must not be given to a new one, a post may still ask for the old one.
    CREATE TABLE new_media (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        file TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL,
        mime TEXT NOT NULL,
        width INTEGER NOT NULL DEFAULT 0,
        height INTEGER NOT NULL DEFAULT 0,
        duration REAL NOT NULL DEFAULT 0,
        size INTEGER NOT NULL DEFAULT 0,
        sha256 TEXT NOT NULL,
        has_audio INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL);
    INSERT INTO new_media SELECT * FROM media;
    -- Files deleted before this change: their numbers may still be in a post.
    DELETE FROM sqlite_sequence WHERE name='new_media';
    INSERT INTO sqlite_sequence(name, seq) SELECT 'new_media', max(
        (SELECT coalesce(max(id), 0) FROM media),
        (SELECT coalesce(max(CAST(j.value AS INTEGER)), 0) FROM posts, json_each(posts.media) j),
        (SELECT coalesce(max(CAST(j.value AS INTEGER)), 0) FROM targets, json_each(targets.options, '$.media') j));
    DROP TABLE media;
    ALTER TABLE new_media RENAME TO media;
    -- The time of day a series wants, which does not exist in the night when summer time begins.
    ALTER TABLE posts ADD COLUMN repeat_time TEXT NOT NULL DEFAULT '';
    """,
    "ALTER TABLE media ADD COLUMN pages INTEGER NOT NULL DEFAULT 0;",  # of a PDF
    """
    -- The last rehearsal of each post type of an account, see checkup.py
    CREATE TABLE checks (
        id INTEGER PRIMARY KEY,
        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        post_type TEXT NOT NULL,
        status TEXT NOT NULL,
        message TEXT NOT NULL DEFAULT '',
        hint TEXT NOT NULL DEFAULT '',
        shot TEXT NOT NULL DEFAULT '',
        checked_at TEXT,
        UNIQUE(account_id, post_type));
    -- '', or a post that waits until the stream starts: 'once' or 'always', see live.py
    ALTER TABLE posts ADD COLUMN on_live TEXT NOT NULL DEFAULT '';
    -- When such a post went out for the last time, and until when a copy of it may still go out
    ALTER TABLE posts ADD COLUMN live_at TEXT NOT NULL DEFAULT '';
    ALTER TABLE posts ADD COLUMN valid_until TEXT NOT NULL DEFAULT '';
    -- What the picture was made from, so that it can be opened and changed again
    ALTER TABLE media ADD COLUMN design TEXT NOT NULL DEFAULT '';
    -- 'live': this key can only say that the stream has started. Anybody who opens the script in OBS can read it.
    ALTER TABLE api_keys ADD COLUMN scope TEXT NOT NULL DEFAULT '';
    """,
]

JSON_FIELDS = {"options", "media"}


def _row(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    record = dict(row)
    for key in JSON_FIELDS & record.keys():
        record[key] = json.loads(record[key])
    return record


class Database:
    def __init__(self, path: Path | str) -> None:
        self._lock = threading.RLock()
        self._depth = 0
        self._con = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._con.row_factory = sqlite3.Row
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA foreign_keys=ON")
        self._con.execute("PRAGMA busy_timeout=5000")
        self._migrate()

    def _migrate(self) -> None:
        version = self._con.execute("PRAGMA user_version").fetchone()[0]
        if version > len(SCHEMA):
            raise RuntimeError("this data directory was written by a newer Castwerk version")
        for number, script in enumerate(SCHEMA[version:], start=version + 1):
            self._con.executescript(f"BEGIN;{script};PRAGMA user_version={number};COMMIT;")

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            if self._depth:  # nested: the outer transaction decides
                self._depth += 1
                try:
                    yield
                finally:
                    self._depth -= 1
                return
            self._con.execute("BEGIN IMMEDIATE")
            self._depth = 1
            try:
                yield
                self._con.execute("COMMIT")
            except BaseException:
                if self._con.in_transaction:  # a full disk can end the transaction by itself, or make COMMIT fail
                    self._con.execute("ROLLBACK")
                raise
            finally:
                self._depth = 0

    def run(self, sql: str, *args: Any) -> int:
        with self._lock:
            return self._con.execute(sql, args).rowcount

    def one(self, sql: str, *args: Any) -> dict | None:
        with self._lock:
            return _row(self._con.execute(sql, args).fetchone())

    def all(self, sql: str, *args: Any) -> list[dict]:
        with self._lock:
            return [_row(row) for row in self._con.execute(sql, args).fetchall()]

    def insert(self, table: str, **values: Any) -> int:
        names = ", ".join(values)
        marks = ", ".join("?" * len(values))
        with self._lock:
            return self._con.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", self._encode(values)).lastrowid

    def update(self, table: str, row_id: int, **values: Any) -> int:
        if not values:
            return 0
        names = ", ".join(f"{name}=?" for name in values)
        with self._lock:
            return self._con.execute(f"UPDATE {table} SET {names} WHERE id=?", [*self._encode(values), row_id]).rowcount

    @staticmethod
    def _encode(values: dict) -> list:
        return [json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for v in values.values()]

    def setting(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM settings WHERE key=?", key)
        return default if row is None else json.loads(row["value"])

    def set_setting(self, key: str, value: Any) -> None:
        self.run(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            key,
            json.dumps(value, ensure_ascii=False),
        )

    def close(self) -> None:
        with self._lock:
            self._con.close()
