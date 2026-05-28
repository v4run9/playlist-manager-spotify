from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from urllib.parse import quote

import requests

from library import connect

RECCOBEATS_URL = "https://api.reccobeats.com/v1/audio-features"
BATCH_SIZE = 40
PACING_SECONDS = 0.5
MAX_RETRIES_429 = 5

FEATURES_SCHEMA = """
CREATE TABLE IF NOT EXISTS audio_features (
    track_id          TEXT PRIMARY KEY,
    acousticness      REAL,
    danceability      REAL,
    energy            REAL,
    instrumentalness  REAL,
    key               INTEGER,
    liveness          REAL,
    loudness          REAL,
    mode              INTEGER,
    speechiness       REAL,
    tempo             REAL,
    valence           REAL,
    duration_ms       INTEGER,
    time_signature    INTEGER,
    recco_href        TEXT,
    fetched_at        TEXT
);

CREATE TABLE IF NOT EXISTS features_failed (
    track_id          TEXT PRIMARY KEY,
    reason            TEXT,
    attempted_at      TEXT
);
"""

FEATURE_FIELDS = (
    "acousticness", "danceability", "energy", "instrumentalness",
    "key", "liveness", "loudness", "mode", "speechiness",
    "tempo", "valence", "duration_ms", "time_signature",
)


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(FEATURES_SCHEMA)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _select_pending(
    conn: sqlite3.Connection,
    limit: int | None,
    playlist_names: list[str] | None,
    all_library: bool,
) -> list[str]:
    base = """
        SELECT DISTINCT t.id
        FROM tracks t
        WHERE t.id NOT IN (SELECT track_id FROM audio_features)
          AND t.id NOT IN (SELECT track_id FROM features_failed)
          AND t.is_local = 0
    """
    params: list = []
    if playlist_names:
        placeholders = ",".join("?" * len(playlist_names))
        base += f"""
          AND t.id IN (
              SELECT pt.track_id FROM playlist_tracks pt
              JOIN playlists p ON p.id = pt.playlist_id
              WHERE LOWER(p.name) IN ({placeholders})
          )
        """
        params.extend(n.lower() for n in playlist_names)
    elif not all_library:
        raise ValueError("must specify scope: playlist_names or all_library=True")
    base += " ORDER BY t.id"
    if limit:
        base += f" LIMIT {int(limit)}"
    return [row[0] for row in conn.execute(base, params).fetchall()]


def _extract_spotify_id_from_href(href: str | None) -> str | None:
    if not href:
        return None
    if "/track/" in href:
        return href.rsplit("/track/", 1)[-1].split("?")[0].strip("/")
    return None


def _fetch_batch(track_ids: list[str]) -> tuple[list[dict], str | None]:
    url = f"{RECCOBEATS_URL}?ids={quote(','.join(track_ids))}"
    headers = {"Accept": "application/json"}
    for attempt in range(MAX_RETRIES_429):
        try:
            r = requests.get(url, headers=headers, timeout=30)
        except requests.RequestException as e:
            return [], f"network: {e}"
        if r.status_code == 200:
            body = r.json()
            content = body.get("content") if isinstance(body, dict) else body
            return (content or []), None
        if r.status_code == 429:
            wait = 2 ** attempt
            print(f"    429 rate-limited; backing off {wait}s")
            time.sleep(wait)
            continue
        return [], f"http {r.status_code}: {r.text[:200]}"
    return [], "exhausted 429 retries"


def sync(
    limit: int | None = None,
    playlist_names: list[str] | None = None,
    all_library: bool = False,
) -> dict:
    conn = connect()
    _ensure_schema(conn)

    pending = _select_pending(conn, limit, playlist_names, all_library)
    total = len(pending)
    if total == 0:
        print("No tracks pending audio features.")
        return {"requested": 0, "fetched": 0, "missing": 0, "errors": 0}

    print(f"Fetching audio features for {total} tracks (batches of {BATCH_SIZE})...")
    started = time.time()
    fetched = missing = errors = 0

    for batch_start in range(0, total, BATCH_SIZE):
        batch = pending[batch_start:batch_start + BATCH_SIZE]
        batch_no = batch_start // BATCH_SIZE + 1
        total_batches = (total + BATCH_SIZE - 1) // BATCH_SIZE
        print(f"  batch {batch_no}/{total_batches} ({len(batch)} ids)", flush=True)

        content, err = _fetch_batch(batch)
        if err:
            # Transient failure (network / exhausted 429 / 5xx). Do NOT record in
            # features_failed — that table permanently excludes tracks from future
            # syncs, and these are retryable. Leave them pending for the next run.
            print(f"    error: {err}; leaving batch pending for retry")
            errors += len(batch)
            time.sleep(PACING_SECONDS)
            continue

        returned_ids: set[str] = set()
        for item in content:
            sid = _extract_spotify_id_from_href(item.get("href"))
            if not sid:
                continue
            returned_ids.add(sid)
            values = [item.get(f) for f in FEATURE_FIELDS]
            conn.execute(
                f"""INSERT OR REPLACE INTO audio_features
                    (track_id, {', '.join(FEATURE_FIELDS)}, recco_href, fetched_at)
                    VALUES (?, {', '.join('?' * len(FEATURE_FIELDS))}, ?, ?)""",
                (sid, *values, item.get("href"), _now_iso()),
            )
            fetched += 1

        for tid in batch:
            if tid not in returned_ids:
                conn.execute(
                    """INSERT OR REPLACE INTO features_failed
                       (track_id, reason, attempted_at) VALUES (?, ?, ?)""",
                    (tid, "not returned by ReccoBeats (likely no coverage)", _now_iso()),
                )
                missing += 1

        conn.commit()
        time.sleep(PACING_SECONDS)

    elapsed = round(time.time() - started, 1)
    conn.close()
    return {
        "requested": total,
        "fetched": fetched,
        "missing": missing,
        "errors": errors,
        "elapsed_s": elapsed,
    }
