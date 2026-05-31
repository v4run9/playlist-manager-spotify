# Agent Handoff — playlist-manager-spotify

Context for a new agent picking up this project. Read this, then `README.md` (usage) and
the project memory (deep detail, see Pointers below). Last updated 2026-05-28.

## What this is

A Python CLI that manages the user's Spotify playlists with Claude as the reasoning layer.
End goal: analyze tracks by musical/atmospheric attributes, flag songs that don't fit a
playlist's vibe, suggest additions, and consolidate/split playlists — applying changes back
to Spotify with the user's confirmation.

The user is the playlist owner (Varun, `vroom125`), library is ~278 playlists / ~5,100 unique
tracks, skewed heavily toward electronic/house/indie.

## Architecture

Python 3.14 CLI → local SQLite (`library.db`) → Claude (Anthropic SDK). Audio features come
from **ReccoBeats** because Spotify deprecated its own audio-features API (Nov 2024).

Module map:
- `cli.py` — argparse command dispatch. Entry point.
- `db.py` — SQLite connection, schema, additive migrations, `playlist_scope_clause`, `now_iso`.
- `spotify_client.py` — spotipy OAuth client. Scopes include playlist-modify, but **no write code calls them yet**.
- `library.py` — `sync`: pulls playlists + tracks → SQLite.
- `features.py` — `features-sync`: fetch ReccoBeats audio features (batched, paced, cached).
- `features_recovery.py` — `features-recover`: recover features ReccoBeats missed via artist search + title match.
- `classifier.py` — `classify`: Claude semantic classifier. **Locked schema/vocab lives here** (`MOODS`, `RHYTHMIC`, `TEXTURES`, `OUTPUT_SCHEMA`, `SYSTEM_PROMPT`). `MODEL_IDS` maps `opus`/`sonnet`/`haiku` aliases to model strings.
- `views.py` — `show`: per-playlist classification review (offline).
- `vibe.py` — `vibe-vet`: flag tracks that don't fit a playlist's vibe (read-only proposal).
- `pilot_playlists.txt` — the 16 playlists used as the working pilot scope (`--pilot`).
- tests — pytest coverage for the title-normalization helpers (`requirements-dev.txt`).

Usage for every command is in `README.md` — not repeated here.

## Current state (what works)

The full read pipeline is built and validated end-to-end:
`sync → features-sync → features-recover → classify → show / vibe-vet`.

- **Library synced**: ~278 playlists, ~5,104 unique tracks. 62 algorithmic playlists are 403 (skipped).
- **Audio features**: ~90% coverage on the 16 pilot playlists after recovery (~763 in `audio_features`,
  ~89 unrecoverable in `features_failed` — some artists, e.g. ZHU, are genuinely absent from ReccoBeats).
- **Classified**: **all 16 pilot playlists** (done 2026-05-29) — 850 distinct tracks, Opus `v1`,
  0 errors, $8.92 for the final 745-track run. Confidence: 415 high / 358 medium / 77 low. "Funky Disco
  House" + "Sultry Nocturnal" were the first two (86 tracks, validated high quality). The wider library
  (beyond the pilot) is still NOT classified.
- **Vibe-vet**: built and validated on "Sultry Nocturnal" (correctly flagged "Feel It Still" +
  "Music Sounds Better with You", "Nightcall" borderline).

DB tables: `playlists`, `tracks`, `artists`, `track_artists`, `playlist_tracks`, `audio_features`,
`features_failed`, `classifications`. See `db.py` (core) and `classifier.py` (`classifications`).

## Constraints you MUST honor

- **Confirm every mutation.** Before any add/remove/delete to a Spotify playlist, show the diff
  and wait for the user's explicit OK. This is the user's chosen safety model — not negotiable.
- **Explicit scope for bulk ops.** Never run `features-sync`/`classify`/etc. library-wide without
  the user choosing it. The CLI enforces a required scope flag; keep it that way. Don't auto-expand
  "while we're at it" — ask first.
- **Narrate progress.** Give brief inline updates during multi-step work; don't go silent.
- Spotify **Premium** is required for the dev app to function (Feb 2026 rule). User has it.
- `ANTHROPIC_API_KEY` in `.env` is required for `classify`/`vibe-vet` (API-console billed, separate
  from any Claude Code subscription).

## Gotchas that will bite you

- **Two Python environments.** Global `python`/`py` lacks the deps. Use `.venv\Scripts\python.exe`.
- **Spotify Feb-2026 rename `tracks`→`items`** across playlist objects AND playlist-items wrappers
  (`item["item"]`, not `item["track"]`). Dump raw JSON before trusting any field path from old docs.
- **ReccoBeats** returns `200 + empty` for tracks it lacks (not an error). Artist entities are sometimes
  fragmented — `features_recovery.py` merges all exact-name matches. Some major artists are simply absent.
- **Windows console UTF-8**: `cli.py` sets `sys.stdout.reconfigure(encoding="utf-8")`; ad-hoc `-c`
  scripts need `$env:PYTHONIOENCODING='utf-8'` or emoji in playlist names crash cp1252.
- **Classification cache key is the model ALIAS (`"opus"`), not the resolved model ID.** The default
  `opus` alias was bumped from `claude-opus-4-7` to `claude-opus-4-8` mid-project, so the 86 already-classified
  tracks (done on 4.7) are still cached under `"opus"` and won't re-run. Result: a silent mix of 4.7-era and
  4.8-era rows under one label. If uniformity matters, bump `CLASSIFIER_VERSION` or clear the `opus` rows.
- **Cost rates in `classifier.py`/`vibe.py` were not re-verified for Opus 4.8** (still 4.7's $5/$25 per MTok).
  Affects only the printed `est_cost_usd`, not behavior.
- **`playlists.accessible`** defaults to 1 for existing rows; the ~62 algorithmic playlists only flip to 0
  on the next live `sync`.

## Remaining work

### 1. Discovery — suggest tracks not in the library that match a playlist's vibe (task #7)
Agreed design: from a playlist's vibe profile (reuse `vibe._build_profile` / the `classifications`
aggregation), have Claude propose candidate tracks from its own musical knowledge → look each up via
**Spotify `/search`** (still available, not deprecated) to confirm it exists and get the track ID →
optionally run candidates through `features` + `classifier` to verify fit → present to the user for
confirmation. New module, e.g. `discovery.py`, + a `discover` CLI command. Read-only until the write path exists.

### 2. Confirm-gated Spotify write path (shared prerequisite)
No mutation code exists yet. Build a `mutations.py` using spotipy `playlist_add_items` /
`playlist_remove_all_occurrences_of_items` (scopes already granted in `spotify_client.py`). **Every
mutation prints a diff and blocks on explicit user confirmation.** After writing, re-`sync` the affected
playlist so the local DB matches Spotify. This unblocks acting on both `vibe-vet`'s proposed removals and
discovery's additions.

### Also worth doing (lower priority)
- Classify beyond the pilot (wider library) — get user OK first (scope). The 16 pilot playlists are done.
- Consolidation/split workflows (the user's broader goal): find playlists with overlapping vibes, or split
  a mood-mismatched cluster out of a playlist. Build on the same profile + classification machinery.

## Pointers (don't re-derive — read these)

- **Project memory** (richest source): `C:\Users\vroom\.claude\projects\C--Users-vroom-Projects-playlist-manager-spotify\memory\project_spotify_claude.md`
  — full stack, every API gotcha, ReccoBeats coverage findings, cost figures, decision history.
  Behavioral rules: `feedback_scope_discipline.md`, `feedback_narrate_progress.md` in the same dir.
- **Git history**: `git log --oneline` — refactor + data-integrity fixes are in the commit messages.
- **Prior session summary** (another agent's review pass): `%TEMP%\spotify-claude-session-summary.md`.
- **Schema/vocabulary**: `classifier.py` is the source of truth (locked; bump `CLASSIFIER_VERSION` only if it changes).
