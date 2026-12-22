"""Upgrading the database of an older version, with everything that is in it."""

import json
import sqlite3

import pytest

from castwerk import db
from castwerk.db import SCHEMA, Database

NOW = "2026-12-01T10:00:00+00:00"


@pytest.fixture
def old(tmp_path):
    """A database as version 3 of the schema left it: files 1 to 3, a post that still names the deleted file 7."""
    path = tmp_path / "castwerk.db"
    con = sqlite3.connect(path)
    con.executescript("".join(f"BEGIN;{script};PRAGMA user_version={n};COMMIT;" for n, script in enumerate(SCHEMA[:3], start=1)))
    for number in (1, 2, 3):
        con.execute("INSERT INTO media(id, name, file, kind, mime, sha256, created_at) VALUES (?,?,?,'image','image/png',?,?)",
                    (number, f"Bild {number} 🎉", f"{number}.png", f"sum{number}", NOW))
    con.execute("INSERT INTO brands(id, name, created_at) VALUES (1, 'Main', ?)", (NOW,))
    con.execute("INSERT INTO accounts(id, brand_id, platform, label, created_at) VALUES (1, 1, 'discord', 'Main', ?)", (NOW,))
    con.execute("INSERT INTO posts(id, brand_id, text, media, created_at, updated_at) VALUES (1, 1, 'Hallo', '[2]', ?, ?)", (NOW, NOW))
    con.execute("INSERT INTO targets(id, post_id, account_id, post_type, options) VALUES (1, 1, 1, 'message', ?)", (json.dumps({"media": [7]}),))
    con.commit()
    con.close()
    return path


def file(name: str) -> dict:
    return {"name": name, "file": name, "kind": "image", "mime": "image/png", "sha256": name, "created_at": NOW}


def test_upgrade_keeps_everything(old):
    new = Database(old)
    assert new.one("PRAGMA user_version")["user_version"] == len(SCHEMA)
    assert [(item["id"], item["name"], item["sha256"]) for item in new.all("SELECT * FROM media ORDER BY id")] == [
        (n, f"Bild {n} 🎉", f"sum{n}") for n in (1, 2, 3)]
    post = new.one("SELECT * FROM posts")
    assert (post["text"], post["media"], post["repeat_time"]) == ("Hallo", [2], "")
    assert new.one("SELECT * FROM targets")["options"] == {"media": [7]}
    assert not new.all("PRAGMA foreign_key_check")
    new.close()


def test_the_number_of_a_deleted_file_is_never_given_out_again(old):
    """A repeating post would publish a picture that nobody chose for it."""
    new = Database(old)
    first = new.insert("media", **file("a.png"))
    new.run("DELETE FROM media")
    assert (first, new.insert("media", **file("b.png"))) == (8, 9)
    new.close()


def test_upgrade_of_an_empty_installation(tmp_path):
    new = Database(tmp_path / "new.db")
    assert new.insert("media", **file("a.png")) == 1
    new.close()


def test_an_upgrade_that_fails_changes_nothing(old, monkeypatch):
    monkeypatch.setattr(db, "SCHEMA", [*SCHEMA, "DROP TABLE media; SELECT nonsense FROM nowhere;"])
    with pytest.raises(sqlite3.OperationalError):
        Database(old)
    monkeypatch.undo()
    new = Database(old)
    assert new.one("SELECT count(*) AS n FROM media")["n"] == 3
    new.close()
