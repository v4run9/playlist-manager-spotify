from __future__ import annotations

from pathlib import Path

import spotipy
from dotenv import load_dotenv
from spotipy.oauth2 import SpotifyOAuth

SCOPES = " ".join([
    "playlist-read-private",
    "playlist-read-collaborative",
    "playlist-modify-private",
    "playlist-modify-public",
    "user-library-read",
])

CACHE_PATH = Path(__file__).parent / ".cache"


def get_client() -> spotipy.Spotify:
    load_dotenv()
    auth = SpotifyOAuth(
        scope=SCOPES,
        cache_path=str(CACHE_PATH),
        open_browser=True,
    )
    return spotipy.Spotify(auth_manager=auth)
