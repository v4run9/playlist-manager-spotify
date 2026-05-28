from __future__ import annotations

import sys

import classifier
import features
import features_recovery
import library
import views
from spotify_client import get_client

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def cmd_playlists() -> None:
    sp = get_client()
    me = sp.current_user()
    print(f"Logged in as: {me['display_name']} ({me['id']})")
    print()

    results = sp.current_user_playlists(limit=50)
    total = 0
    skipped = 0
    while results:
        for pl in results["items"]:
            if pl is None:
                skipped += 1
                continue
            items_meta = pl.get("items") or pl.get("tracks") or {}
            count = items_meta.get("total", 0)
            name = pl.get("name", "<unnamed>")
            owner_info = pl.get("owner") or {}
            owner = owner_info.get("display_name") or owner_info.get("id") or "?"
            owned_by_me = owner_info.get("id") == me["id"]
            marker = "*" if owned_by_me else " "
            print(f"{marker} {count:>4}  {name}  ({owner})")
            total += 1
        results = sp.next(results) if results.get("next") else None
    print()
    msg = f"{total} playlists total (* = owned by you)"
    if skipped:
        msg += f"; {skipped} skipped (null entries from Spotify)"
    print(msg)


def cmd_sync() -> None:
    sp = get_client()
    stats = library.sync(sp)
    print()
    print("Sync complete:")
    for k, v in stats.items():
        print(f"  {k}: {v}")


PILOT_FILE = "pilot_playlists.txt"


def _parse_scope_args(args: list[str]) -> tuple[list[str] | None, bool, int | None]:
    playlists: list[str] | None = None
    all_library = False
    limit: int | None = None
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--pilot":
            with open(PILOT_FILE, encoding="utf-8") as f:
                playlists = [ln.strip() for ln in f if ln.strip()]
            i += 1
        elif a == "--playlists" and i + 1 < len(args):
            playlists = [p.strip() for p in args[i + 1].split(",") if p.strip()]
            i += 2
        elif a == "--playlist" and i + 1 < len(args):
            playlists = [args[i + 1]]
            i += 2
        elif a == "--all":
            all_library = True
            i += 1
        elif a == "--limit" and i + 1 < len(args):
            limit = int(args[i + 1])
            i += 2
        else:
            print(f"unknown arg: {a}")
            sys.exit(1)
    if not playlists and not all_library:
        print("error: must specify scope. Use --pilot, --playlist NAME, --playlists 'a,b,c', or --all")
        sys.exit(2)
    return playlists, all_library, limit


def cmd_features_sync() -> None:
    playlists, all_library, limit = _parse_scope_args(sys.argv[2:])
    stats = features.sync(limit=limit, playlist_names=playlists, all_library=all_library)
    print()
    print("Features sync complete:")
    for k, v in stats.items():
        print(f"  {k}: {v}")


def cmd_features_recover() -> None:
    artist = None
    dry_run = False
    all_failed = False
    args = sys.argv[2:]
    i = 0
    while i < len(args):
        if args[i] == "--artist" and i + 1 < len(args):
            artist = args[i + 1]
            i += 2
        elif args[i] == "--dry-run":
            dry_run = True
            i += 1
        elif args[i] == "--all-failed":
            all_failed = True
            i += 1
        else:
            print(f"unknown arg: {args[i]}")
            sys.exit(1)
    if not artist and not all_failed:
        print("error: must specify --artist NAME or --all-failed")
        sys.exit(2)
    stats = features_recovery.recover(artist_name=artist, dry_run=dry_run)
    print()
    print("Recovery complete:")
    for k, v in stats.items():
        print(f"  {k}: {v}")


def cmd_classify() -> None:
    playlists = None
    all_library = False
    limit = None
    model = "opus"
    effort = "high"
    concurrency = 5
    args = sys.argv[2:]
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--pilot":
            with open(PILOT_FILE, encoding="utf-8") as f:
                playlists = [ln.strip() for ln in f if ln.strip()]
            i += 1
        elif a == "--playlists" and i + 1 < len(args):
            playlists = [p.strip() for p in args[i + 1].split(",") if p.strip()]
            i += 2
        elif a == "--playlist" and i + 1 < len(args):
            playlists = [args[i + 1]]
            i += 2
        elif a == "--all":
            all_library = True
            i += 1
        elif a == "--model" and i + 1 < len(args):
            model = args[i + 1]
            i += 2
        elif a == "--effort" and i + 1 < len(args):
            effort = args[i + 1]
            i += 2
        elif a == "--limit" and i + 1 < len(args):
            limit = int(args[i + 1])
            i += 2
        elif a == "--concurrency" and i + 1 < len(args):
            concurrency = int(args[i + 1])
            i += 2
        else:
            print(f"unknown arg: {a}")
            sys.exit(1)
    if model not in classifier.MODEL_IDS:
        print(f"error: --model must be one of {list(classifier.MODEL_IDS)}")
        sys.exit(2)
    if not playlists and not all_library:
        print("error: must specify scope (--pilot, --playlist, --playlists, or --all)")
        sys.exit(2)
    stats = classifier.classify(
        model_alias=model, effort=effort, playlist_names=playlists,
        all_library=all_library, limit=limit, concurrency=concurrency,
    )
    print()
    print("Classification complete:")
    for k, v in stats.items():
        print(f"  {k}: {v}")


def cmd_show() -> None:
    args = sys.argv[2:]
    model = "opus"
    name_parts = []
    i = 0
    while i < len(args):
        if args[i] == "--model" and i + 1 < len(args):
            model = args[i + 1]
            i += 2
        else:
            name_parts.append(args[i])
            i += 1
    if not name_parts:
        print('usage: py cli.py show "<playlist name>" [--model opus|sonnet|haiku]')
        sys.exit(2)
    views.show_playlist(" ".join(name_parts), model=model)


COMMANDS = {
    "playlists": cmd_playlists,
    "sync": cmd_sync,
    "features-sync": cmd_features_sync,
    "features-recover": cmd_features_recover,
    "classify": cmd_classify,
    "show": cmd_show,
}


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print("Usage: py cli.py <command>")
        print()
        print("Commands:")
        for name in COMMANDS:
            print(f"  {name}")
        sys.exit(1)
    COMMANDS[sys.argv[1]]()


if __name__ == "__main__":
    main()
