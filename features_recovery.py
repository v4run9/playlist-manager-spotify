from __future__ import annotations

import re
import sqlite3
import time
from datetime import datetime, timezone

import requests

from features import FEATURE_FIELDS, PACING_SECONDS, _now_iso
from library import connect

RECCO_BASE = "https://api.reccobeats.com/v1"
HEADERS = {"Accept": "application/json"}
ARTIST_PAGE_SIZE = 40

_FEAT_PAREN_RE = re.compile(r"\(\s*(feat|ft|featuring)\.?\s+[^)]*\)", re.IGNORECASE)
_FEAT_TAIL_RE = re.compile(r"\b(feat|ft|featuring)\.?\s+.*", re.IGNORECASE)
_NONALNUM_RE = re.compile(r"[^a-z0-9]+")


def _norm(title: str) -> str:
    s = title.lower()
    s = _NONALNUM_RE.sub("", s)
    return s


def _norm_loose(title: str) -> str:
    """Same as _norm but strips feat./featuring annotations.

    Critically does NOT strip ' - <suffix>' (Original Mix, Remix, Radio Edit, etc.)
    — those mark distinct musical works and must not collapse together.
    """
    s = title.lower()
    s = _FEAT_PAREN_RE.sub("", s)
    s = _FEAT_TAIL_RE.sub("", s)
    s = _NONALNUM_RE.sub("", s)
    return s


def _get(url: str) -> tuple[dict | None, int]:
    for attempt in range(6):
        try:
            r = requests.get(url, headers=HEADERS, timeout=20)
        except requests.RequestException:
            time.sleep(min(2 ** attempt, 30))
            continue
        if r.status_code == 200:
            return r.json(), 200
        if r.status_code == 429:
            time.sleep(2 ** attempt)
            continue
        return None, r.status_code
    return None, 0


def _search_artist_all(name: str) -> list[str]:
    """Return all artist entity IDs whose name exactly matches (case-insensitive).

    ReccoBeats sometimes fragments a single artist across multiple entities
    (e.g. Disclosure has 4 separate entries). Returning all of them lets the
    caller merge tracks across entities.
    """
    body, status = _get(f"{RECCO_BASE}/artist/search?searchText={requests.utils.quote(name)}")
    if not body:
        return []
    content = body.get("content") or []
    target = name.strip().lower()
    return [c["id"] for c in content if (c.get("name") or "").strip().lower() == target]


def _fetch_all_artist_tracks(recco_artist_id: str) -> list[dict]:
    all_tracks: list[dict] = []
    page = 0
    total_pages: int | None = None
    while True:
        body, status = _get(
            f"{RECCO_BASE}/artist/{recco_artist_id}/track?page={page}&size={ARTIST_PAGE_SIZE}"
        )
        if not body:
            break
        content = body.get("content") or []
        all_tracks.extend(content)
        if total_pages is None:
            total_pages = body.get("totalPages", 1)
        page += 1
        if page >= total_pages:
            break
        time.sleep(PACING_SECONDS)
        if page > 500:
            break
    return all_tracks


def _match_titles(
    missed: list[tuple[str, str]],
    recco_tracks: list[dict],
) -> dict[str, tuple[str, str, str]]:
    """Returns user_track_id -> (recco_id, match_tier, recco_title)."""
    exact_idx: dict[str, dict] = {}
    loose_idx: dict[str, dict] = {}
    for t in recco_tracks:
        title = t.get("trackTitle") or ""
        n = _norm(title)
        nl = _norm_loose(title)
        exact_idx.setdefault(n, t)
        loose_idx.setdefault(nl, t)

    matches: dict[str, tuple[str, str, str]] = {}
    for user_tid, user_title in missed:
        n = _norm(user_title)
        if n in exact_idx:
            tr = exact_idx[n]
            matches[user_tid] = (tr["id"], "exact", tr["trackTitle"])
            continue
        nl = _norm_loose(user_title)
        if nl and nl in loose_idx:
            tr = loose_idx[nl]
            matches[user_tid] = (tr["id"], "loose", tr["trackTitle"])
    return matches


def _fetch_features_by_recco(recco_track_id: str) -> dict | None:
    body, status = _get(f"{RECCO_BASE}/track/{recco_track_id}/audio-features")
    if status == 200 and body:
        return body
    return None


def _store_features(conn: sqlite3.Connection, user_tid: str, features: dict, recco_href: str | None) -> None:
    values = [features.get(f) for f in FEATURE_FIELDS]
    conn.execute(
        f"""INSERT OR REPLACE INTO audio_features
            (track_id, {', '.join(FEATURE_FIELDS)}, recco_href, fetched_at)
            VALUES (?, {', '.join('?' * len(FEATURE_FIELDS))}, ?, ?)""",
        (user_tid, *values, recco_href, _now_iso()),
    )
    conn.execute("DELETE FROM features_failed WHERE track_id = ?", (user_tid,))


def _missed_by_artist(conn: sqlite3.Connection, artist_name_filter: str | None) -> dict[str, list[tuple[str, str]]]:
    """Returns {artist_name: [(track_id, track_name), ...]} for tracks in features_failed."""
    q = """
        SELECT a.name, t.id, t.name
        FROM features_failed ff
        JOIN tracks t ON t.id = ff.track_id
        JOIN track_artists ta ON ta.track_id = t.id AND ta.position = 0
        JOIN artists a ON a.id = ta.artist_id
    """
    params: list = []
    if artist_name_filter:
        q += " WHERE LOWER(a.name) = LOWER(?)"
        params.append(artist_name_filter)
    grouped: dict[str, list[tuple[str, str]]] = {}
    for artist, tid, title in conn.execute(q, params):
        grouped.setdefault(artist, []).append((tid, title))
    return grouped


def _recover_one_artist(
    conn: sqlite3.Connection,
    artist: str,
    missed: list[tuple[str, str]],
    dry_run: bool,
    stats: dict,
) -> None:
    recco_artist_ids = _search_artist_all(artist)
    if not recco_artist_ids:
        print(f"    artist not found in ReccoBeats; skipping")
        stats["artists_without_recco"] += 1
        stats["unmatched"] += len(missed)
        return
    print(f"    recco artist entities: {len(recco_artist_ids)}")
    stats["artists_with_recco"] += 1
    time.sleep(PACING_SECONDS)

    recco_tracks: list[dict] = []
    seen_ids: set[str] = set()
    for aid in recco_artist_ids:
        tracks = _fetch_all_artist_tracks(aid)
        new = [t for t in tracks if t["id"] not in seen_ids]
        for t in new:
            seen_ids.add(t["id"])
        recco_tracks.extend(new)
        time.sleep(PACING_SECONDS)
    print(f"    recco has {len(recco_tracks)} unique tracks across {len(recco_artist_ids)} entities")

    match_map = _match_titles(missed, recco_tracks)
    stats["matched"] += len(match_map)
    stats["unmatched"] += len(missed) - len(match_map)

    for user_tid, user_title in missed:
        if user_tid in match_map:
            recco_id, tier, recco_title = match_map[user_tid]
            print(f"    [{tier}] {user_title!r} -> {recco_title!r}")
            if not dry_run:
                feats = _fetch_features_by_recco(recco_id)
                if feats:
                    href = f"https://api.reccobeats.com/v1/track/{recco_id}"
                    _store_features(conn, user_tid, feats, href)
                    stats["fetched"] += 1
                time.sleep(PACING_SECONDS)
        else:
            print(f"    [miss] {user_title!r}")

    if not dry_run:
        conn.commit()


def recover(artist_name: str | None = None, dry_run: bool = False) -> dict:
    conn = connect()
    grouped = _missed_by_artist(conn, artist_name)
    if not grouped:
        return {"artists_total": 0, "matched": 0, "fetched": 0, "unmatched": 0}

    print(f"Recovering features for {len(grouped)} artist(s) covering "
          f"{sum(len(v) for v in grouped.values())} missed track(s)")
    if dry_run:
        print("(DRY RUN — no DB writes, no features fetches)")

    stats = {
        "artists_with_recco": 0,
        "artists_without_recco": 0,
        "matched": 0,
        "fetched": 0,
        "unmatched": 0,
    }

    for i, (artist, missed) in enumerate(sorted(grouped.items()), 1):
        print(f"\n  [{i}/{len(grouped)}] {artist}  ({len(missed)} missed)", flush=True)
        try:
            _recover_one_artist(conn, artist, missed, dry_run, stats)
        except Exception as e:
            print(f"    error processing {artist!r}: {type(e).__name__}: {e}; skipping")
            stats["unmatched"] += len(missed)

    conn.close()
    return {
        "artists_total": len(grouped),
        "missed_total": sum(len(v) for v in grouped.values()),
        **stats,
    }
