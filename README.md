# playlist-manager-spotify

Analyze and curate Spotify playlists with Claude. The tool syncs your library into a
local SQLite database, enriches tracks with audio features, classifies each track's
mood/energy/texture/etc. with Claude, and uses those classifications to review playlists
(flag tracks that don't fit) — with discovery and a write-back path still in progress.

## Setup

Requires Python 3.14, a Spotify **Premium** account, and an Anthropic API key.

```powershell
# from the project root
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Copy `.env.example` to `.env` and fill in:

```
SPOTIPY_CLIENT_ID=...           # from developer.spotify.com (redirect URI http://127.0.0.1:8888/callback)
SPOTIPY_CLIENT_SECRET=...
SPOTIPY_REDIRECT_URI=http://127.0.0.1:8888/callback
ANTHROPIC_API_KEY=sk-ant-...    # from console.anthropic.com (billed via the API console)
```

Run everything with the venv interpreter: `.\.venv\Scripts\python.exe cli.py <command>`
(shown as `py cli.py <command>` below for brevity).

## The pipeline

Commands build on each other in this order:

```
sync  →  features-sync  →  features-recover  →  classify  →  show / vibe-vet
```

## Commands

### `playlists` — list your Spotify playlists (live)
```
py cli.py playlists
```

### `sync` — pull your library into SQLite
```
py cli.py sync
```
Fetches all playlists + tracks into `library.db`. Spotify-owned algorithmic playlists
(Discover Weekly, etc.) return 403 and are skipped.

### `features-sync` — fetch audio features from ReccoBeats
```
py cli.py features-sync --pilot
py cli.py features-sync --playlist "Funky Disco House"
py cli.py features-sync --all --limit 200
```
Requires an explicit scope: `--pilot` (reads `pilot_playlists.txt`), `--playlist NAME`,
`--playlists "A,B,C"`, or `--all`. `--limit N` caps the count.

### `features-recover` — recover features ReccoBeats missed
```
py cli.py features-recover --artist "deadmau5"
py cli.py features-recover --all-failed
py cli.py features-recover --all-failed --dry-run
```
Many tracks (esp. electronic / remixes) aren't found by direct ID lookup. This finds them
via artist search + title match. `--dry-run` reports matches without writing.

### `classify` — classify tracks with Claude
```
py cli.py classify --pilot --model opus
py cli.py classify --playlist "Sultry Nocturnal" --model haiku --limit 5
```
Same scope flags as `features-sync`, plus `--model opus|sonnet|haiku` (default `opus`),
`--effort low|medium|high` (default `high`; ignored for haiku), `--concurrency N` (default 5).
Results are cached per (track, model); re-running skips already-classified tracks.

### `show` — review a playlist's classifications
```
py cli.py show "Sultry Nocturnal"
py cli.py show "Funky Disco House" --model haiku
```
Prints the playlist's mood/energy/texture/etc. distribution plus each track's
classification and vibe summary. Fully offline (reads the DB).

### `vibe-vet` — flag tracks that don't fit a playlist's vibe
```
py cli.py vibe-vet "Sultry Nocturnal"
py cli.py vibe-vet "Funky Disco House" --model opus --effort high
```
Computes the playlist's collective vibe profile, then has Claude flag tracks that break it
(proposed removals + borderline, each with a reason). **Read-only — proposes, never modifies
the playlist.** Requires the playlist to be classified first.

## Notes

- Bulk commands (`features-sync`, `classify`) require an explicit scope flag — there is no
  accidental "run on everything" default.
- `show` and `vibe-vet` operate on the classified set; classify a playlist before vetting it.
- Audio features come from ReccoBeats (Spotify deprecated its own audio-features API in 2024).
