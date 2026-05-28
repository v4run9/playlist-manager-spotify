from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import spotipy
from spotipy.exceptions import SpotifyException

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


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _iter_user_playlists(sp: spotipy.Spotify) -> Iterable[dict]:
    results = sp.current_user_playlists(limit=50)
    while results:
        for pl in results["items"]:
            if pl is not None:
                yield pl
        results = sp.next(results) if results.get("next") else None


def _iter_playlist_items(sp: spotipy.Spotify, playlist_id: str) -> Iterable[dict]:
    results = sp.playlist_items(
        playlist_id,
        limit=100,
        additional_types=("track",),
    )
    while results:
        for item in results["items"]:
            if item is not None:
                yield item
        results = sp.next(results) if results.get("next") else None


def _upsert_playlist(conn: sqlite3.Connection, pl: dict) -> None:
    items_meta = pl.get("items") or pl.get("tracks") or {}
    owner = pl.get("owner") or {}
    conn.execute(
        """
        INSERT INTO playlists
            (id, name, owner_id, owner_name, description, public, collaborative,
             snapshot_id, track_count, accessible, synced_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
        ON CONFLICT(id) DO UPDATE SET
            name=excluded.name,
            owner_id=excluded.owner_id,
            owner_name=excluded.owner_name,
            description=excluded.description,
            public=excluded.public,
            collaborative=excluded.collaborative,
            snapshot_id=excluded.snapshot_id,
            track_count=excluded.track_count,
            accessible=1,
            synced_at=excluded.synced_at
        """,
        (
            pl["id"],
            pl.get("name"),
            owner.get("id"),
            owner.get("display_name"),
            pl.get("description"),
            int(bool(pl.get("public"))),
            int(bool(pl.get("collaborative"))),
            pl.get("snapshot_id"),
            items_meta.get("total", 0),
            _now_iso(),
        ),
    )


def _upsert_track(conn: sqlite3.Connection, track: dict) -> str | None:
    tid = track.get("id")
    if not tid:
        return None
    album = track.get("album") or {}
    conn.execute(
        """
        INSERT INTO tracks
            (id, name, album_id, album_name, duration_ms, explicit, popularity, is_local)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            name=excluded.name,
            album_id=excluded.album_id,
            album_name=excluded.album_name,
            duration_ms=excluded.duration_ms,
            explicit=excluded.explicit,
            popularity=excluded.popularity,
            is_local=excluded.is_local
        """,
        (
            tid,
            track.get("name"),
            album.get("id"),
            album.get("name"),
            track.get("duration_ms"),
            int(bool(track.get("explicit"))),
            track.get("popularity"),
            int(bool(track.get("is_local"))),
        ),
    )
    for pos, artist in enumerate(track.get("artists") or []):
        aid = artist.get("id")
        if not aid:
            continue
        conn.execute(
            "INSERT OR REPLACE INTO artists (id, name) VALUES (?, ?)",
            (aid, artist.get("name")),
        )
        conn.execute(
            """INSERT OR REPLACE INTO track_artists (track_id, artist_id, position)
               VALUES (?, ?, ?)""",
            (tid, aid, pos),
        )
    return tid


def sync(sp: spotipy.Spotify) -> dict:
    conn = connect()
    started = time.time()
    stats = {"playlists": 0, "tracks_seen": 0, "tracks_unique": 0, "skipped_items": 0}
    seen_track_ids: set[str] = set()

    playlists = list(_iter_user_playlists(sp))
    print(f"Found {len(playlists)} playlists. Syncing tracks...")
    stats["forbidden_playlists"] = 0

    for i, pl in enumerate(playlists, 1):
        _upsert_playlist(conn, pl)
        pid = pl["id"]
        name = pl.get("name", "<unnamed>")
        items_meta = pl.get("items") or pl.get("tracks") or {}
        total = items_meta.get("total", 0)
        print(f"  [{i}/{len(playlists)}] {name} ({total} tracks)", flush=True)

        conn.execute("DELETE FROM playlist_tracks WHERE playlist_id = ?", (pid,))

        if total == 0:
            stats["playlists"] += 1
            conn.commit()
            continue

        try:
            for pos, item in enumerate(_iter_playlist_items(sp, pid)):
                track = item.get("item") or item.get("track")
                if track is None:
                    stats["skipped_items"] += 1
                    continue
                tid = _upsert_track(conn, track)
                if tid is None:
                    stats["skipped_items"] += 1
                    continue
                conn.execute(
                    """INSERT OR REPLACE INTO playlist_tracks
                       (playlist_id, track_id, position, added_at) VALUES (?, ?, ?, ?)""",
                    (pid, tid, pos, item.get("added_at")),
                )
                stats["tracks_seen"] += 1
                seen_track_ids.add(tid)
        except SpotifyException as e:
            reason = {
                403: "forbidden (likely Spotify-owned algorithmic playlist)",
                404: "not found (deleted or unavailable)",
                410: "gone",
            }.get(e.http_status, f"HTTP {e.http_status}")
            print(f"    -> {reason}; skipping")
            conn.execute("UPDATE playlists SET accessible = 0 WHERE id = ?", (pid,))
            stats["forbidden_playlists"] += 1
        stats["playlists"] += 1
        conn.commit()

    stats["tracks_unique"] = len(seen_track_ids)
    stats["elapsed_s"] = round(time.time() - started, 1)
    conn.close()
    return stats
