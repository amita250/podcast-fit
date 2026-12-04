"""Every call to the Spotify Web API lives here.

This is the only module that knows Spotify's URLs and JSON shapes. It hands
the rest of the project `Episode` / `PlaylistItem` objects and plain URIs.

Playlists are only ever touched through their items endpoint. This client
has no way to change a playlist's name, description, cover or visibility.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import date, datetime
from typing import Any

import requests

from .models import Episode
from .playlist_sync import PlaylistItem

API_BASE = "https://api.spotify.com/v1"
PAGE_SIZE = 50          # max page size for library/show/playlist listings
WRITE_BATCH_SIZE = 100  # max URIs per add/remove call
MAX_RETRIES = 3


class SpotifyError(RuntimeError):
    def __init__(self, status: int, message: str, url: str):
        super().__init__(f"Spotify API {status} on {url}: {message}")
        self.status = status
        self.url = url


def parse_timestamp(value: str | None) -> datetime | None:
    """'2026-11-20T08:15:00Z' -> aware datetime (UTC)."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class SpotifyClient:
    def __init__(
        self,
        access_token: str,
        market: str = "IL",
        session: requests.Session | None = None,
        sleep=time.sleep,
    ):
        self.market = market
        self._session = session or requests.Session()
        self._session.headers.update({"Authorization": f"Bearer {access_token}"})
        self._sleep = sleep  # injectable so tests don't really wait
        self.calls = 0
        self.retries = 0
        self.write_calls = 0

    # ------------------------------------------------------------------ HTTP

    def _request(self, method: str, path_or_url: str, **kwargs: Any) -> dict[str, Any]:
        url = path_or_url if path_or_url.startswith("http") else f"{API_BASE}{path_or_url}"
        for attempt in range(MAX_RETRIES + 1):
            self.calls += 1
            if method != "GET":
                self.write_calls += 1
            resp = self._session.request(method, url, timeout=30, **kwargs)

            if resp.status_code == 429 and attempt < MAX_RETRIES:
                # Rate limited: Spotify says how long to wait.
                self.retries += 1
                wait = int(resp.headers.get("Retry-After", "1"))
                self._sleep(wait + 1)
                continue
            if resp.status_code >= 500 and attempt < MAX_RETRIES:
                self.retries += 1
                self._sleep(2 ** attempt)
                continue

            if resp.status_code >= 400:
                try:
                    message = resp.json().get("error", {}).get("message", resp.text)
                except ValueError:
                    message = resp.text
                raise SpotifyError(resp.status_code, message, url)

            if not resp.content:
                return {}
            return resp.json()

        raise SpotifyError(resp.status_code, "gave up after retries", url)  # pragma: no cover

    def _paginate(self, path: str, params: dict[str, Any] | None = None,
                  max_items: int | None = None) -> Iterator[dict[str, Any]]:
        """Follow `next` links until done (or until max_items were yielded)."""
        params = {"limit": PAGE_SIZE, **(params or {})}
        url: str | None = path
        yielded = 0
        while url:
            page = self._request("GET", url, params=params)
            params = None  # `next` already carries the query string
            for item in page.get("items", []):
                if item is None:  # Spotify occasionally returns null entries
                    continue
                yield item
                yielded += 1
                if max_items is not None and yielded >= max_items:
                    return
            url = page.get("next")

    # --------------------------------------------------------------- reading

    @staticmethod
    def _show_summary(show: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": show["id"],
            "name": show.get("name", ""),
            "description": show.get("description", ""),
            "total_episodes": show.get("total_episodes"),
        }

    def get_followed_shows(self) -> list[dict[str, Any]]:
        """Podcasts saved in your library: [{'id', 'name', 'description', ...}]"""
        return [self._show_summary(entry["show"])
                for entry in self._paginate("/me/shows") if entry.get("show")]

    def get_show(self, show_id: str) -> dict[str, Any]:
        data = self._request("GET", f"/shows/{show_id}", params={"market": self.market})
        return self._show_summary(data)

    def get_show_episodes(self, show_id: str, show_name: str | None = None,
                          max_episodes: int = 50) -> list[Episode]:
        """Most recent episodes of a show (Spotify returns newest first)."""
        items = self._paginate(
            f"/shows/{show_id}/episodes",
            params={"market": self.market},
            max_items=max_episodes,
        )
        return [Episode.from_spotify(i, show_id=show_id, show_name=show_name) for i in items]

    def get_saved_episodes(self, max_episodes: int = 50) -> list[Episode]:
        """Your saved episodes ("Your Episodes"), most recently saved first."""
        episodes = []
        for entry in self._paginate("/me/episodes", params={"market": self.market},
                                    max_items=max_episodes):
            data = entry.get("episode")
            if not data:
                continue
            saved = parse_timestamp(entry.get("added_at"))
            episodes.append(Episode.from_spotify(
                data, saved_at=saved.date() if saved else date.min))
        return episodes

    def get_episode(self, episode_id: str) -> Episode:
        data = self._request("GET", f"/episodes/{episode_id}",
                             params={"market": self.market})
        return Episode.from_spotify(data)

    def get_playlist_items(self, playlist_id: str) -> list[PlaylistItem]:
        """Items in a playlist, in order, with when each was added.
        Works only for playlists you own or collaborate on."""
        items = []
        for entry in self._paginate(f"/playlists/{playlist_id}/items"):
            # The field was renamed from 'track' to 'item' in 2026; accept both.
            obj = entry.get("item") or entry.get("track")
            if obj and obj.get("uri"):
                items.append(PlaylistItem(obj["uri"], parse_timestamp(entry.get("added_at"))))
        return items

    def get_playlist_uris(self, playlist_id: str) -> list[str]:
        return [item.uri for item in self.get_playlist_items(playlist_id)]

    # --------------------------------------------------------------- writing

    def add_to_playlist(self, playlist_id: str, uris: list[str]) -> None:
        for i in range(0, len(uris), WRITE_BATCH_SIZE):
            self._request("POST", f"/playlists/{playlist_id}/items",
                          json={"uris": uris[i:i + WRITE_BATCH_SIZE]})

    def remove_from_playlist(self, playlist_id: str, uris: list[str]) -> None:
        for i in range(0, len(uris), WRITE_BATCH_SIZE):
            batch = uris[i:i + WRITE_BATCH_SIZE]
            self._request("DELETE", f"/playlists/{playlist_id}/items",
                          json={"items": [{"uri": u} for u in batch]})
