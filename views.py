from __future__ import annotations

import json
import sqlite3
from collections import Counter

from library import connect


def _fmt_list(raw: str | None, limit: int | None = None) -> str:
    try:
        items = json.loads(raw) if raw else []
    except (json.JSONDecodeError, TypeError):
        items = []
    if limit:
        items = items[:limit]
    return ", ".join(items)


def _resolve_playlist(conn: sqlite3.Connection, name: str):
    rows = conn.execute(
        "SELECT id, name FROM playlists WHERE LOWER(name) = LOWER(?)", (name,)
    ).fetchall()
    if not rows:
        return None
    return rows[0]


def show_playlist(name: str, model: str = "opus") -> None:
    conn = connect()
    pl = _resolve_playlist(conn, name)
    if not pl:
        print(f"No playlist matching {name!r}.")
        return
    pid, pname = pl

    total_tracks = conn.execute(
        "SELECT COUNT(*) FROM playlist_tracks WHERE playlist_id = ?", (pid,)
    ).fetchone()[0]

    rows = conn.execute("""
        SELECT t.name,
               (SELECT a.name FROM track_artists ta JOIN artists a ON a.id=ta.artist_id
                WHERE ta.track_id=t.id ORDER BY ta.position LIMIT 1) AS artist,
               cl.mood_primary, cl.moods_secondary, cl.energy_class,
               cl.rhythmic_primary, cl.rhythmic_secondary, cl.texture,
               cl.vocal_style, cl.attention_demand, cl.danceability_class,
               cl.primary_genre, cl.sub_genres, cl.vibe_summary,
               cl.classifier_confidence, cl.had_features
        FROM playlist_tracks pt
        JOIN tracks t ON t.id = pt.track_id
        JOIN classifications cl ON cl.track_id = pt.track_id AND cl.model = ?
        WHERE pt.playlist_id = ?
        ORDER BY pt.position
    """, (model, pid)).fetchall()

    classified = len(rows)
    print("=" * 78)
    print(f"  {pname}")
    print(f"  {classified}/{total_tracks} classified  (model={model})")
    print("=" * 78)

    if not rows:
        print("  No classifications yet for this model. Run:")
        print(f'    py cli.py classify --playlist "{pname}" --model {model}')
        return

    # ---- distribution summary ----
    def dist(idx):
        return dict(Counter(r[idx] for r in rows).most_common())

    print("  DISTRIBUTION")
    print(f"    mood:    {dist(2)}")
    print(f"    energy:  {dist(4)}")
    print(f"    rhythm:  {dist(5)}")
    print(f"    vocal:   {dist(8)}")
    print(f"    attn:    {dist(9)}")
    print(f"    dance:   {dist(10)}")
    print(f"    genre:   {dist(11)}")
    print(f"    conf:    {dist(14)}")
    tex_counter = Counter()
    for r in rows:
        try:
            tex_counter.update(json.loads(r[7]) if r[7] else [])
        except (json.JSONDecodeError, TypeError):
            pass
    print(f"    texture: {dict(tex_counter.most_common(8))}")
    print("-" * 78)

    # ---- per-track detail ----
    for r in rows:
        (name_, artist, mood_p, moods_s, energy, rhy_p, rhy_s, texture,
         vocal, attn, dance, genre, subg, vibe, conf, had_feat) = r
        sec = _fmt_list(moods_s)
        mood_str = mood_p + (f" (+{sec})" if sec else "")
        feat_flag = "" if had_feat else " ~no-features"
        print(f"  {name_}  —  {artist or '?'}")
        print(f"    {mood_str} | {energy} energy | {rhy_p} | {dance} | "
              f"{vocal} | {attn} attn | {genre} [{conf}{feat_flag}]")
        sub = _fmt_list(subg)
        if sub:
            print(f"    sub-genres: {sub}   texture: {_fmt_list(texture, 4)}")
        else:
            print(f"    texture: {_fmt_list(texture, 4)}")
        if vibe:
            print(f"    “{vibe}”")
        print()

    conn.close()
