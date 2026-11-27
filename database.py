"""SQLite persistence for photos, person boxes, previews and share links."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS photos (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    manage_key   TEXT NOT NULL UNIQUE,
    orig_name    TEXT NOT NULL,
    width        INTEGER NOT NULL,
    height       INTEGER NOT NULL,
    stored_path  TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS boxes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    photo_id    INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    name        TEXT NOT NULL DEFAULT '',
    x0          INTEGER NOT NULL,
    y0          INTEGER NOT NULL,
    x1          INTEGER NOT NULL,
    y1          INTEGER NOT NULL,
    consented   INTEGER NOT NULL DEFAULT 0 CHECK (consented IN (0, 1)),
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS boxes_photo ON boxes(photo_id);

CREATE TABLE IF NOT EXISTS previews (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    preview_key     TEXT NOT NULL UNIQUE,
    photo_id        INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    selected_box_id INTEGER REFERENCES boxes(id) ON DELETE SET NULL,
    x               INTEGER NOT NULL,
    y               INTEGER NOT NULL,
    width           INTEGER NOT NULL,
    height          INTEGER NOT NULL,
    created_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS previews_photo ON previews(photo_id);

CREATE TABLE IF NOT EXISTS links (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    link_key        TEXT NOT NULL UNIQUE,
    preview_id      INTEGER UNIQUE REFERENCES previews(id) ON DELETE SET NULL,
    photo_id        INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    selected_box_id INTEGER REFERENCES boxes(id) ON DELETE SET NULL,
    x               INTEGER NOT NULL,
    y               INTEGER NOT NULL,
    width           INTEGER NOT NULL,
    height          INTEGER NOT NULL,
    created_at      TEXT NOT NULL
);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: str):
        self.path = path
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
