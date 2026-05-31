"""Vibe-vet: flag tracks that don't fit a playlist's collective vibe.

Read-only. Computes a playlist's vibe profile from existing classifications,
asks Claude to flag tracks that diverge, and prints a proposed-removals list.
Does NOT mutate the Spotify playlist — the confirm-gated write path is separate.
"""

from __future__ import annotations

import json
from collections import Counter

import anthropic
from dotenv import load_dotenv

from classifier import MODEL_IDS
from db import connect

load_dotenv()

# core categorical fields used for the divergence heuristic + the prompt
CORE_FIELDS = ("mood_primary", "energy_class", "rhythmic_primary",
               "vocal_style", "attention_demand", "danceability_class", "primary_genre")

VET_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "playlist_vibe": {"type": "string"},
        "flagged": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "index": {"type": "integer"},
                    "verdict": {"type": "string", "enum": ["remove", "borderline"]},
                    "reason": {"type": "string"},
                },
                "required": ["index", "verdict", "reason"],
            },
        },
    },
    "required": ["playlist_vibe", "flagged"],
}

SYSTEM_PROMPT = """You are curating a playlist. You are given the playlist's collective \
vibe profile (the dominant moods, energy, textures, rhythmic feels, etc. across its tracks) \
and a numbered list of its tracks with each track's classification. Your job: identify tracks \
that don't belong to the playlist's core vibe.

Judge holistically, the way a thoughtful DJ would. A track belongs if it shares the playlist's \
essential atmosphere and would not jar a listener if it came on. Be conservative:
- Do NOT flag a track just because one attribute differs from the mode. A tempo or genre \
  outlier that still carries the same mood/energy/atmosphere belongs.
- DO flag tracks whose overall feel breaks the spell — e.g. a bright, high-energy party track \
  inside an intimate late-night set, or an aggressive track inside a serene one.

For each track that doesn't fit, return its index, a verdict, and a one-line reason:
- "remove": clearly breaks the vibe.
- "borderline": arguably fits but worth the user's attention.

Tracks that fit are not returned. Also return a one-sentence characterization of the \
playlist's core vibe. The per-track "divergence" number is a rough heuristic hint only — \
trust your own judgment over it."""


def _resolve_playlist(conn, name):
    return conn.execute(
        "SELECT id, name FROM playlists WHERE LOWER(name) = LOWER(?)", (name,)
    ).fetchone()


def _load_classified(conn, pid, model):
    return conn.execute("""
        SELECT pt.track_id, t.name,
               (SELECT a.name FROM track_artists ta JOIN artists a ON a.id=ta.artist_id
                WHERE ta.track_id=t.id ORDER BY ta.position LIMIT 1) AS artist,
               cl.mood_primary, cl.moods_secondary, cl.energy_class, cl.rhythmic_primary,
               cl.rhythmic_secondary, cl.texture, cl.vocal_style, cl.attention_demand,
               cl.danceability_class, cl.primary_genre
        FROM playlist_tracks pt
        JOIN tracks t ON t.id = pt.track_id
        JOIN classifications cl ON cl.track_id = pt.track_id AND cl.model = ?
        WHERE pt.playlist_id = ?
        ORDER BY pt.position
    """, (model, pid)).fetchall()


def _parse_textures(raw):
    try:
        return json.loads(raw) if raw else []
    except (json.JSONDecodeError, TypeError):
        return []


def _build_profile(rows):
    field_idx = {"mood_primary": 3, "energy_class": 5, "rhythmic_primary": 6,
                 "vocal_style": 9, "attention_demand": 10, "danceability_class": 11,
                 "primary_genre": 12}
    profile = {}
    for f, idx in field_idx.items():
        profile[f] = Counter(r[idx] for r in rows)
    tex = Counter()
    for r in rows:
        tex.update(_parse_textures(r[8]))
    profile["texture"] = tex
    n = len(rows)
    # "signature" textures: present in >=25% of tracks
    profile["signature_textures"] = {t for t, c in tex.items() if c >= max(2, n * 0.25)}
    profile["_n"] = n
    return profile


def _divergence(row, profile):
    field_idx = {"mood_primary": 3, "energy_class": 5, "rhythmic_primary": 6,
                 "vocal_style": 9, "attention_demand": 10, "danceability_class": 11,
                 "primary_genre": 12}
    score = 0
    for f, idx in field_idx.items():
        dominant = profile[f].most_common(1)[0][0]
        if row[idx] != dominant:
            score += 1
    track_tex = set(_parse_textures(row[8]))
    if profile["signature_textures"] and not (track_tex & profile["signature_textures"]):
        score += 2  # shares none of the playlist's signature textures
    return score


def _profile_summary(profile):
    def top(field, k=4):
        return ", ".join(f"{v}×{c}" for v, c in profile[field].most_common(k))
    return (
        f"  mood:    {top('mood_primary')}\n"
        f"  energy:  {top('energy_class')}\n"
        f"  rhythm:  {top('rhythmic_primary')}\n"
        f"  vocal:   {top('vocal_style')}\n"
        f"  attn:    {top('attention_demand')}\n"
        f"  dance:   {top('danceability_class')}\n"
        f"  genre:   {top('primary_genre')}\n"
        f"  texture: {top('texture', 6)}\n"
        f"  signature textures: {', '.join(sorted(profile['signature_textures'])) or '(none dominant)'}"
    )


def _track_line(i, row):
    (_tid, name, artist, mood, moods_s, energy, rhy, _rhy_s, texture,
     vocal, attn, dance, genre) = row
    sec = ",".join(_parse_textures(moods_s))
    mood_str = mood + (f"(+{sec})" if sec else "")
    tex = ",".join(_parse_textures(texture)[:3])
    return (f"{i:>3} | {name[:34]} — {(artist or '?')[:20]} | {mood_str} | {energy} | "
            f"{rhy} | {tex} | {vocal} | {attn} | {dance} | {genre}")


def vet_playlist(name, model="opus", effort="high"):
    conn = connect()
    pl = _resolve_playlist(conn, name)
    if not pl:
        print(f"No playlist matching {name!r}.")
        return
    pid, pname = pl

    total = conn.execute(
        "SELECT COUNT(*) FROM playlist_tracks WHERE playlist_id = ?", (pid,)
    ).fetchone()[0]
    rows = _load_classified(conn, pid, model)
    if not rows:
        print(f"No '{model}' classifications for {pname!r}. Run:")
        print(f'  py cli.py classify --playlist "{pname}" --model {model}')
        return
    if len(rows) < total:
        print(f"Note: {len(rows)}/{total} tracks classified — vetting only the classified ones.\n")

    profile = _build_profile(rows)

    print("=" * 78)
    print(f"  VIBE-VET: {pname}  ({len(rows)} classified tracks, model={model})")
    print("=" * 78)
    print(_profile_summary(profile))
    print("-" * 78)

    # indexed track list with divergence hint, most-divergent first in the prompt
    indexed = list(enumerate(rows, 1))
    track_lines = []
    for i, row in indexed:
        div = _divergence(row, profile)
        track_lines.append((div, f"{_track_line(i, row)} | divergence={div}"))
    track_lines.sort(key=lambda x: -x[0])

    user_msg = (
        f'Playlist: "{pname}"\n\n'
        f"COLLECTIVE VIBE PROFILE (value×count):\n{_profile_summary(profile)}\n\n"
        f"TRACKS (index | name — artist | mood | energy | rhythmic | texture | "
        f"vocal | attn | dance | genre | divergence-hint):\n"
        + "\n".join(line for _, line in track_lines)
    )

    client = anthropic.Anthropic()
    kwargs = {
        "model": MODEL_IDS[model],
        "max_tokens": 8000,
        "system": [{"type": "text", "text": SYSTEM_PROMPT,
                    "cache_control": {"type": "ephemeral"}}],
    }
    oc = {"format": {"type": "json_schema", "schema": VET_SCHEMA}}
    if model in ("opus", "sonnet"):
        kwargs["thinking"] = {"type": "adaptive"}
        oc["effort"] = effort
    kwargs["output_config"] = oc

    resp = client.messages.create(messages=[{"role": "user", "content": user_msg}], **kwargs)
    text = next((b.text for b in resp.content if b.type == "text"), None)
    if text is None:
        print(f"No result (stop_reason={resp.stop_reason}).")
        return
    result = json.loads(text)

    by_index = {i: row for i, row in indexed}
    flagged = result.get("flagged", [])
    removes = [f for f in flagged if f["verdict"] == "remove"]
    borders = [f for f in flagged if f["verdict"] == "borderline"]

    print(f"\n  Core vibe (Claude): {result.get('playlist_vibe', '')}\n")

    def render(group, label):
        if not group:
            return
        print(f"  {label} ({len(group)}):")
        for f in sorted(group, key=lambda x: x["index"]):
            row = by_index.get(f["index"])
            if not row:
                continue
            name, artist = row[1], row[2] or "?"
            print(f"    • {name} — {artist}")
            print(f"      {f['reason']}")
        print()

    render(removes, "PROPOSED REMOVALS")
    render(borders, "BORDERLINE")

    if not flagged:
        print("  No tracks flagged — the playlist is internally consistent.\n")

    print("-" * 78)
    print(f"  {len(removes)} proposed removal(s), {len(borders)} borderline, "
          f"out of {len(rows)} classified.")
    print("  This is a PROPOSAL — nothing was changed. Confirm which to remove and the "
          "Spotify write step will be wired separately.")

    u = resp.usage
    rates = {"opus": (5, 25), "sonnet": (3, 15), "haiku": (1, 5)}
    rin, rout = rates[model]
    cost = (u.input_tokens / 1e6 * rin
            + (getattr(u, "cache_read_input_tokens", 0) or 0) / 1e6 * rin * 0.1
            + (getattr(u, "cache_creation_input_tokens", 0) or 0) / 1e6 * rin * 1.25
            + u.output_tokens / 1e6 * rout)
    print(f"  (~${cost:.3f} this run)")
    conn.close()
