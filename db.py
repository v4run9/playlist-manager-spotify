"""Shared database access: connection, core schema/migrations, and small
query helpers used across library/features/classifier/views."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).parent / "library.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS playlists (
    id              TEXT PRIMARY KEY,
    name            TEXT,
    owner_id        TEXT,
    owner_name      TEXT,
    description     TEXT,
    public          INTEGER,
    collaborative   INTEGER,
    snapshot_id     TEXT,
    track_count     INTEGER,
    accessible      INTEGER DEFAULT 1,
    synced_at       TEXT
);

CREATE TABLE IF NOT EXISTS tracks (
    id              TEXT PRIMARY KEY,
    name            TEXT,
    album_id        TEXT,
    album_name      TEXT,
    duration_ms     INTEGER,
    explicit        INTEGER,
    popularity      INTEGER,
    is_local        INTEGER
);

CREATE TABLE IF NOT EXISTS artists (
    id              TEXT PRIMARY KEY,
    name            TEXT
);

CREATE TABLE IF NOT EXISTS track_artists (
    track_id        TEXT,
    artist_id       TEXT,
    position        INTEGER,
    PRIMARY KEY (track_id, artist_id)
);

CREATE TABLE IF NOT EXISTS playlist_tracks (
    playlist_id     TEXT,
    track_id        TEXT,
    position        INTEGER,
    added_at        TEXT,
    PRIMARY KEY (playlist_id, position)
);

CREATE INDEX IF NOT EXISTS idx_playlist_tracks_track ON playlist_tracks(track_id);
CREATE INDEX IF NOT EXISTS idx_track_artists_artist ON track_artists(artist_id);
"""


def _migrate(conn: sqlite3.Connection) -> None:
    """Apply additive schema changes to pre-existing databases."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(playlists)")}
    if "accessible" not in cols:
        conn.execute("ALTER TABLE playlists ADD COLUMN accessible INTEGER DEFAULT 1")
        conn.commit()


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def playlist_scope_clause(playlist_names: list[str]) -> tuple[str, list[str]]:
    """SQL fragment + params restricting track alias ``t`` to the named playlists.

    Returns a clause beginning with ``AND t.id IN (...)`` intended to be appended
    to a query whose tracks table is aliased ``t``. Caller owns the
    "must specify a scope" / all-library decision; this only builds the filter.
    """
    placeholders = ",".join("?" * len(playlist_names))
    clause = f"""
          AND t.id IN (
              SELECT pt.track_id FROM playlist_tracks pt
              JOIN playlists p ON p.id = pt.playlist_id
              WHERE LOWER(p.name) IN ({placeholders})
          )
    """
    return clause, [n.lower() for n in playlist_names]
