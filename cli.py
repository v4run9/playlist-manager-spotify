from __future__ import annotations

import argparse
import sys

import classifier
import features
import features_recovery
import library
import vibe
import views
from spotify_client import get_client

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PILOT_FILE = "pilot_playlists.txt"


def _print_stats(header: str, stats: dict) -> None:
    print()
    print(header)
    for k, v in stats.items():
        print(f"  {k}: {v}")


def _add_scope_args(p: argparse.ArgumentParser) -> None:
    """Add the mutually-exclusive scope selector shared by bulk commands."""
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--pilot", action="store_true",
                   help=f"use the playlists listed in {PILOT_FILE}")
    g.add_argument("--playlist", metavar="NAME", help="a single playlist by name")
    g.add_argument("--playlists", metavar="A,B,C", help="comma-separated playlist names")
    g.add_argument("--all", dest="all_library", action="store_true",
                   help="every track in the library")
    p.add_argument("--limit", type=int, help="cap the number of tracks processed")


def _resolve_scope(args: argparse.Namespace) -> tuple[list[str] | None, bool]:
    """Turn parsed scope flags into (playlist_names, all_library)."""
    if args.pilot:
        with open(PILOT_FILE, encoding="utf-8") as f:
            return [ln.strip() for ln in f if ln.strip()], False
    if args.playlist:
        return [args.playlist], False
    if args.playlists:
        return [p.strip() for p in args.playlists.split(",") if p.strip()], False
    return None, True  # --all (group is required, so one branch always matches)


def cmd_playlists(args: argparse.Namespace) -> None:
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


def cmd_sync(args: argparse.Namespace) -> None:
    stats = library.sync(get_client())
    _print_stats("Sync complete:", stats)


def cmd_features_sync(args: argparse.Namespace) -> None:
    names, all_library = _resolve_scope(args)
    stats = features.sync(limit=args.limit, playlist_names=names, all_library=all_library)
    _print_stats("Features sync complete:", stats)


def cmd_features_recover(args: argparse.Namespace) -> None:
    # --all-failed leaves args.artist None, which recover() treats as "all artists".
    stats = features_recovery.recover(artist_name=args.artist, dry_run=args.dry_run)
    _print_stats("Recovery complete:", stats)


def cmd_classify(args: argparse.Namespace) -> None:
    names, all_library = _resolve_scope(args)
    stats = classifier.classify(
        model_alias=args.model, effort=args.effort, playlist_names=names,
        all_library=all_library, limit=args.limit, concurrency=args.concurrency,
    )
    _print_stats("Classification complete:", stats)


def cmd_show(args: argparse.Namespace) -> None:
    views.show_playlist(" ".join(args.name), model=args.model)


def cmd_vibe_vet(args: argparse.Namespace) -> None:
    vibe.vet_playlist(" ".join(args.name), model=args.model, effort=args.effort)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="py cli.py")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("playlists", help="list Spotify playlists (live)").set_defaults(
        func=cmd_playlists)
    sub.add_parser("sync", help="sync library into SQLite").set_defaults(func=cmd_sync)

    fs = sub.add_parser("features-sync", help="fetch ReccoBeats audio features")
    _add_scope_args(fs)
    fs.set_defaults(func=cmd_features_sync)

    fr = sub.add_parser("features-recover", help="recover missed features via artist search")
    g = fr.add_mutually_exclusive_group(required=True)
    g.add_argument("--artist", metavar="NAME", help="recover a single artist's misses")
    g.add_argument("--all-failed", dest="all_failed", action="store_true",
                   help="recover every artist with misses")
    fr.add_argument("--dry-run", dest="dry_run", action="store_true",
                    help="report matches without writing or fetching")
    fr.set_defaults(func=cmd_features_recover)

    cl = sub.add_parser("classify", help="classify tracks with Claude")
    _add_scope_args(cl)
    cl.add_argument("--model", choices=list(classifier.MODEL_IDS), default="opus")
    cl.add_argument("--effort", default="high")
    cl.add_argument("--concurrency", type=int, default=5)
    cl.set_defaults(func=cmd_classify)

    sh = sub.add_parser("show", help="review a playlist's classifications")
    sh.add_argument("name", nargs="+", help="playlist name (may contain spaces)")
    sh.add_argument("--model", default="opus")
    sh.set_defaults(func=cmd_show)

    vv = sub.add_parser("vibe-vet", help="flag tracks that don't fit a playlist's vibe")
    vv.add_argument("name", nargs="+", help="playlist name (may contain spaces)")
    vv.add_argument("--model", choices=list(classifier.MODEL_IDS), default="opus")
    vv.add_argument("--effort", default="high")
    vv.set_defaults(func=cmd_vibe_vet)

    return parser


def main() -> None:
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
