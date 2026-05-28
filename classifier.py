from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

import anthropic
from dotenv import load_dotenv

from library import connect

load_dotenv()

CLASSIFIER_VERSION = "v1"

MODEL_IDS = {
    "opus": "claude-opus-4-8",
    "sonnet": "claude-sonnet-4-6",
    "haiku": "claude-haiku-4-5",
}

# ---- Controlled vocabularies (locked schema) ----
MOODS = [
    "bright_joyful", "warm_feelgood", "cool_stylish", "sensual_intimate",
    "romantic", "melancholic", "dreamy_nostalgic", "dark_brooding",
    "tense_suspenseful", "aggressive_defiant", "playful_quirky", "euphoric",
    "serene_meditative",
]
RHYTHMIC = [
    "ambient_beatless", "steady_pulse", "head_nod_groove", "funky_syncopated",
    "four_on_the_floor", "latin_afro_groove", "hiphop_bounce", "reggae_dub_onedrop",
    "rock_drive", "breakbeat", "halftime_heavy", "build_drop_festival", "swing_shuffle",
]
TEXTURES = [
    "acoustic_organic", "electronic_synthetic", "warm_analog", "glossy_polished",
    "gritty_raw", "minimal_spacious", "dense_layered", "bass_heavy", "percussive",
    "psychedelic", "tropical_sunlit", "nocturnal_neon", "lofi", "cinematic",
]
ENERGY = ["very_low", "low", "moderate", "high", "very_high"]
VOCAL = [
    "instrumental", "non_lyrical_vocals", "lyrical_subtle",
    "lyrical_prominent", "spoken_word", "rapped",
]
ATTENTION = ["background", "casual", "engaged", "demanding"]
DANCE = ["none", "head_bob", "groove", "floor_filler"]
GENRE = [
    "electronic", "hip_hop", "rock", "indie", "jazz", "classical", "folk", "pop",
    "rnb", "soul", "funk", "house", "lofi", "ambient", "latin", "world",
    "experimental", "other",
]
CONFIDENCE = ["high", "medium", "low"]

OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "mood_primary": {"type": "string", "enum": MOODS},
        "moods_secondary": {"type": "array", "items": {"type": "string", "enum": MOODS}},
        "energy_class": {"type": "string", "enum": ENERGY},
        "rhythmic_primary": {"type": "string", "enum": RHYTHMIC},
        "rhythmic_secondary": {"type": "array", "items": {"type": "string", "enum": RHYTHMIC}},
        "texture": {"type": "array", "items": {"type": "string", "enum": TEXTURES}},
        "vocal_style": {"type": "string", "enum": VOCAL},
        "attention_demand": {"type": "string", "enum": ATTENTION},
        "danceability_class": {"type": "string", "enum": DANCE},
        "primary_genre": {"type": "string", "enum": GENRE},
        "sub_genres": {"type": "array", "items": {"type": "string"}},
        "vibe_summary": {"type": "string"},
        "lyrical_theme": {"type": "string"},
        "standout_notes": {"type": "string"},
        "classifier_confidence": {"type": "string", "enum": CONFIDENCE},
    },
    "required": [
        "mood_primary", "moods_secondary", "energy_class", "rhythmic_primary",
        "rhythmic_secondary", "texture", "vocal_style", "attention_demand",
        "danceability_class", "primary_genre", "sub_genres", "vibe_summary",
        "lyrical_theme", "standout_notes", "classifier_confidence",
    ],
}

SYSTEM_PROMPT = """You are a music classifier. For each track you receive (name, \
artist(s), album, and — when available — ReccoBeats audio features), output a single \
structured classification describing its intrinsic musical and atmospheric properties.

You are building a database used to curate playlists by composing these properties \
(e.g. a "date night" query might select sensual_intimate mood + warm_analog/minimal_spacious \
texture + background attention). So classify the track as it *is*, not for any particular use.

Use your own knowledge of the track and artist as the primary signal. When audio features \
are provided, use them to ground and sanity-check your judgment (energy/valence/danceability/\
tempo/acousticness/instrumentalness/speechiness). When features are unavailable, classify from \
knowledge alone and lower the confidence accordingly.

FIELD GUIDANCE:

mood_primary (pick exactly 1) + moods_secondary (0-2 more): the emotional/aesthetic character.
  bright_joyful, warm_feelgood, cool_stylish (sophisticated/suave), sensual_intimate (bodily/close),
  romantic (tender/sentimental love), melancholic, dreamy_nostalgic, dark_brooding,
  tense_suspenseful (on-edge/anticipatory), aggressive_defiant, playful_quirky, euphoric, serene_meditative.

energy_class (1): perceived energy — very_low | low | moderate | high | very_high. Listener perception, not just loudness.

rhythmic_primary (1) + rhythmic_secondary (0-2): the dominant rhythmic feel.
  ambient_beatless, steady_pulse (metronomic/motorik), head_nod_groove, funky_syncopated,
  four_on_the_floor (house/disco kick-every-beat), latin_afro_groove, hiphop_bounce,
  reggae_dub_onedrop, rock_drive (backbeat), breakbeat (chopped/broken), halftime_heavy (trap/doom drag),
  build_drop_festival, swing_shuffle (triplet feel). Never collapse distinct feels — pick the dominant one.

texture (1-4): sonic palette / atmosphere. Composes.
  acoustic_organic, electronic_synthetic, warm_analog (vintage tape/analog synths), glossy_polished,
  gritty_raw, minimal_spacious, dense_layered, bass_heavy, percussive, psychedelic,
  tropical_sunlit, nocturnal_neon, lofi, cinematic.

vocal_style (1): instrumental | non_lyrical_vocals (ah/oh/scat/wordless) | lyrical_subtle (lyrics present but not foregrounded) | lyrical_prominent | spoken_word | rapped.

attention_demand (1): how much it pulls focus — background (zones out fine) | casual | engaged (rewards attention) | demanding (hard to talk over).

danceability_class (1): none | head_bob | groove | floor_filler.

primary_genre (1): broad bucket from the enum. sub_genres (1-3): free-form specific tags (e.g. "deep house", "psychedelic funk", "bossa nova").

vibe_summary: 1-2 vivid sentences capturing the feel and a sense of when it fits.
lyrical_theme: brief, or "n/a" if instrumental.
standout_notes: anything unusual that matters for matching (e.g. "30-second ambient outro", "tempo shifts halfway"). Empty string if nothing notable.

classifier_confidence: high (you know this track/artist well, or features corroborate) | medium | low (obscure track, no features, guessing from name/artist).

Respect the count limits: moods_secondary 0-2, rhythmic_secondary 0-2, texture 1-4, sub_genres 1-3."""


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS classifications (
        track_id              TEXT,
        classifier_version    TEXT,
        model                 TEXT,
        mood_primary          TEXT,
        moods_secondary       TEXT,
        energy_class          TEXT,
        rhythmic_primary      TEXT,
        rhythmic_secondary    TEXT,
        texture               TEXT,
        vocal_style           TEXT,
        attention_demand      TEXT,
        danceability_class    TEXT,
        primary_genre         TEXT,
        sub_genres            TEXT,
        vibe_summary          TEXT,
        lyrical_theme         TEXT,
        standout_notes        TEXT,
        classifier_confidence TEXT,
        had_features          INTEGER,
        classified_at         TEXT,
        PRIMARY KEY (track_id, classifier_version, model)
    );
    """)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _select_pending(conn, model_alias, playlist_names, all_library, limit):
    # A track is pending if it has no classification for this (version, model),
    # OR it was previously classified WITHOUT features but now has them — those
    # get re-classified so the recovered features can ground the judgment.
    # (_store uses INSERT OR REPLACE on the same key, so the row is overwritten.)
    base = """
        SELECT DISTINCT t.id, t.name, t.album_name
        FROM tracks t
        WHERE t.is_local = 0
          AND (
              NOT EXISTS (
                  SELECT 1 FROM classifications c
                  WHERE c.track_id = t.id
                    AND c.classifier_version = ? AND c.model = ?
              )
              OR EXISTS (
                  SELECT 1 FROM classifications c
                  WHERE c.track_id = t.id
                    AND c.classifier_version = ? AND c.model = ?
                    AND c.had_features = 0
                    AND EXISTS (
                        SELECT 1 FROM audio_features af WHERE af.track_id = t.id
                    )
              )
          )
    """
    params = [CLASSIFIER_VERSION, model_alias, CLASSIFIER_VERSION, model_alias]
    if playlist_names:
        ph = ",".join("?" * len(playlist_names))
        base += f"""
          AND t.id IN (
              SELECT pt.track_id FROM playlist_tracks pt
              JOIN playlists p ON p.id = pt.playlist_id
              WHERE LOWER(p.name) IN ({ph})
          )
        """
        params.extend(n.lower() for n in playlist_names)
    elif not all_library:
        raise ValueError("must specify scope")
    base += " ORDER BY t.id"
    if limit:
        base += f" LIMIT {int(limit)}"
    return conn.execute(base, params).fetchall()


def _load_track_context(conn, track_id):
    artists = [r[0] for r in conn.execute(
        """SELECT a.name FROM track_artists ta JOIN artists a ON a.id = ta.artist_id
           WHERE ta.track_id = ? ORDER BY ta.position""", (track_id,)).fetchall()]
    feat = conn.execute(
        """SELECT energy, valence, danceability, acousticness, instrumentalness,
                  speechiness, liveness, loudness, tempo, key, mode
           FROM audio_features WHERE track_id = ?""", (track_id,)).fetchone()
    return artists, feat


def _build_user_message(name, album, artists, feat):
    lines = [f'Track: "{name}"', f"Artist(s): {', '.join(artists) if artists else 'unknown'}"]
    if album:
        lines.append(f'Album: "{album}"')
    if feat:
        e, v, d, ac, inst, sp, li, lo, te, ke, mo = feat
        lines.append("Audio features (ReccoBeats; 0-1 unless noted):")
        lines.append(
            f"  energy={e}, valence={v}, danceability={d}, acousticness={ac}, "
            f"instrumentalness={inst}, speechiness={sp}, liveness={li}, "
            f"loudness={lo}dB, tempo={te}bpm, key={ke}, mode={mo}"
        )
    else:
        lines.append("Audio features: unavailable — classify from knowledge; set confidence accordingly.")
    return "\n".join(lines)


def _request_kwargs(model_alias, effort):
    kwargs = {
        "model": MODEL_IDS[model_alias],
        "max_tokens": 6000,
        "system": [{
            "type": "text",
            "text": SYSTEM_PROMPT,
            "cache_control": {"type": "ephemeral"},
        }],
    }
    output_config = {"format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}}
    if model_alias in ("opus", "sonnet"):
        kwargs["thinking"] = {"type": "adaptive"}
        output_config["effort"] = effort
    kwargs["output_config"] = output_config
    return kwargs


def _classify_one(client, base_kwargs, user_message):
    resp = client.messages.create(
        messages=[{"role": "user", "content": user_message}],
        **base_kwargs,
    )
    text = next((b.text for b in resp.content if b.type == "text"), None)
    if text is None:
        raise ValueError(f"no text block (stop_reason={resp.stop_reason})")
    data = json.loads(text)
    return data, resp.usage


def _coerce_lists(data):
    # enforce count limits the JSON schema can't express
    data["moods_secondary"] = (data.get("moods_secondary") or [])[:2]
    data["rhythmic_secondary"] = (data.get("rhythmic_secondary") or [])[:2]
    data["texture"] = (data.get("texture") or [])[:4] or ["minimal_spacious"]
    data["sub_genres"] = (data.get("sub_genres") or [])[:3]
    return data


def _store(conn, track_id, model_alias, data, had_features):
    conn.execute("""
        INSERT OR REPLACE INTO classifications (
            track_id, classifier_version, model, mood_primary, moods_secondary,
            energy_class, rhythmic_primary, rhythmic_secondary, texture, vocal_style,
            attention_demand, danceability_class, primary_genre, sub_genres,
            vibe_summary, lyrical_theme, standout_notes, classifier_confidence,
            had_features, classified_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        track_id, CLASSIFIER_VERSION, model_alias,
        data["mood_primary"], json.dumps(data["moods_secondary"]),
        data["energy_class"], data["rhythmic_primary"], json.dumps(data["rhythmic_secondary"]),
        json.dumps(data["texture"]), data["vocal_style"], data["attention_demand"],
        data["danceability_class"], data["primary_genre"], json.dumps(data["sub_genres"]),
        data["vibe_summary"], data["lyrical_theme"], data["standout_notes"],
        data["classifier_confidence"], int(had_features), _now_iso(),
    ))


def classify(model_alias="opus", effort="high", playlist_names=None,
             all_library=False, limit=None, concurrency=5):
    conn = connect()
    _ensure_schema(conn)
    pending = _select_pending(conn, model_alias, playlist_names, all_library, limit)
    total = len(pending)
    if total == 0:
        print("No tracks pending classification for this (version, model).")
        return {"requested": 0}

    client = anthropic.Anthropic()
    base_kwargs = _request_kwargs(model_alias, effort)
    print(f"Classifying {total} tracks with model={model_alias} "
          f"({MODEL_IDS[model_alias]}), effort={effort if model_alias!='haiku' else 'n/a'}, "
          f"concurrency={concurrency}")

    # Prepare per-track inputs
    jobs = []
    for tid, name, album in pending:
        artists, feat = _load_track_context(conn, tid)
        msg = _build_user_message(name, album, artists, feat)
        jobs.append((tid, name, msg, feat is not None))

    done = 0
    errors = 0
    usage_tot = {"in": 0, "cache_read": 0, "cache_write": 0, "out": 0}
    write_lock = threading.Lock()

    def work(job):
        tid, name, msg, had_features = job
        data, usage = _classify_one(client, base_kwargs, msg)
        return tid, name, _coerce_lists(data), had_features, usage

    # Warm the prompt cache with the first job synchronously, then fan out.
    def handle_result(tid, name, data, had_features, usage):
        nonlocal done
        with write_lock:
            _store(conn, tid, model_alias, data, had_features)
            conn.commit()
            usage_tot["in"] += usage.input_tokens
            usage_tot["out"] += usage.output_tokens
            usage_tot["cache_read"] += getattr(usage, "cache_read_input_tokens", 0) or 0
            usage_tot["cache_write"] += getattr(usage, "cache_creation_input_tokens", 0) or 0
            done += 1
            conf = data["classifier_confidence"]
            print(f"  [{done}/{total}] {name[:48]:48}  {data['mood_primary']:18} "
                  f"{data['primary_genre']:11} (conf={conf})", flush=True)

    try:
        handle_result(*work(jobs[0]))
    except Exception as e:
        errors += 1
        print(f"  first job failed: {type(e).__name__}: {e}")

    rest = jobs[1:]
    if rest:
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = {pool.submit(work, j): j for j in rest}
            for fut in as_completed(futures):
                try:
                    handle_result(*fut.result())
                except Exception as e:
                    errors += 1
                    j = futures[fut]
                    print(f"  error on {j[1][:40]!r}: {type(e).__name__}: {e}")

    conn.close()

    # cost estimate (Opus 4.8 $5/$25; Sonnet 4.6 $3/$15; Haiku 4.5 $1/$5 per MTok)
    rates = {"opus": (5, 25), "sonnet": (3, 15), "haiku": (1, 5)}
    rin, rout = rates[model_alias]
    cost = (
        usage_tot["in"] / 1e6 * rin
        + usage_tot["cache_read"] / 1e6 * rin * 0.1
        + usage_tot["cache_write"] / 1e6 * rin * 1.25
        + usage_tot["out"] / 1e6 * rout
    )
    return {
        "requested": total,
        "classified": done,
        "errors": errors,
        "tokens": usage_tot,
        "est_cost_usd": round(cost, 2),
    }
