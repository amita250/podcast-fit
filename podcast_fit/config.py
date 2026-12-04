"""Settings.

Two kinds, kept apart on purpose:
  * secrets (keys, tokens)    -> environment variables / .env, never in Git
  * preferences (profiles)    -> config.yaml, safe to share
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from .filters import FilterRules

DEFAULT_REDIRECT_URI = "http://127.0.0.1:8888/callback"


class ConfigError(ValueError):
    pass


# ------------------------------------------------------------------ secrets


@dataclass(frozen=True)
class Secrets:
    client_id: str
    client_secret: str
    refresh_token: str | None
    redirect_uri: str = DEFAULT_REDIRECT_URI


def load_secrets(env_path: Path | None = Path(".env"),
                 require_refresh_token: bool = True) -> Secrets:
    if env_path and env_path.exists():
        load_dotenv(env_path)

    client_id = os.getenv("SPOTIFY_CLIENT_ID", "").strip()
    client_secret = os.getenv("SPOTIFY_CLIENT_SECRET", "").strip()
    refresh_token = os.getenv("SPOTIFY_REFRESH_TOKEN", "").strip() or None

    missing = [name for name, value in [
        ("SPOTIFY_CLIENT_ID", client_id),
        ("SPOTIFY_CLIENT_SECRET", client_secret),
    ] if not value]
    if require_refresh_token and not refresh_token:
        missing.append("SPOTIFY_REFRESH_TOKEN")
    if missing:
        raise ConfigError(f"Missing environment variables: {', '.join(missing)}")

    return Secrets(
        client_id=client_id,
        client_secret=client_secret,
        refresh_token=refresh_token,
        redirect_uri=os.getenv("SPOTIFY_REDIRECT_URI", DEFAULT_REDIRECT_URI).strip(),
    )


# --------------------------------------------------------------- profiles


@dataclass(frozen=True)
class Profile:
    name: str
    playlist_id: str
    rules: FilterRules
    min_count: int = 4
    max_count: int = 7
    rotate_after_days: int = 14
    include_saved: bool = True
    saved_within_days: int = 60
    # "followed" = every podcast in your library, or an explicit list of show IDs
    shows: str | tuple[str, ...] = "followed"


@dataclass(frozen=True)
class AppConfig:
    profiles: list[Profile]
    market: str = "IL"
    episodes_per_show: int = 50     # how far back to look in each show
    saved_episodes_limit: int = 50  # how many of your saved episodes to read
    state_file: Path = Path("state/rotation.json")
    rotation_memory_days: int = 60  # how long a rotated episode stays out


def _positive_int(raw: dict[str, Any], key: str, default: int, where: str,
                  minimum: int = 1) -> int:
    try:
        value = int(raw.get(key, default))
    except (TypeError, ValueError):
        raise ConfigError(f"{where}: '{key}' must be a whole number") from None
    if value < minimum:
        raise ConfigError(f"{where}: '{key}' must be at least {minimum}")
    return value


def _parse_profile(raw: dict[str, Any], index: int) -> Profile:
    where = f"profiles[{index}]"
    for key in ("name", "playlist_id", "min_minutes", "max_minutes"):
        if raw.get(key) in (None, ""):
            raise ConfigError(f"{where}: '{key}' is required")

    shows = raw.get("shows", "followed")
    if isinstance(shows, list):
        if not shows:
            raise ConfigError(f"{where}: 'shows' list is empty")
        shows = tuple(str(s).strip() for s in shows)
    elif shows != "followed":
        raise ConfigError(f"{where}: 'shows' must be 'followed' or a list of show IDs")

    languages = raw.get("languages")
    try:
        rules = FilterRules(
            min_minutes=float(raw["min_minutes"]),
            max_minutes=float(raw["max_minutes"]),
            use_remaining_time=bool(raw.get("use_remaining_time", True)),
            include_played=bool(raw.get("include_played", False)),
            max_age_days=raw.get("max_age_days", 120),
            languages=tuple(languages) if languages else None,
            max_per_show=raw.get("max_per_show"),
            started_episodes=str(raw.get("started_episodes", "last")),
        )
    except ValueError as exc:
        raise ConfigError(f"{where}: {exc}") from exc

    # Version 1 used a single fixed size. Still accepted: min = max = it.
    if "target_count" in raw and "min_count" not in raw and "max_count" not in raw:
        fixed = _positive_int(raw, "target_count", 10, where)
        min_count = max_count = fixed
    else:
        min_count = _positive_int(raw, "min_count", 4, where)
        max_count = _positive_int(raw, "max_count", max(7, min_count), where)
    if max_count < min_count:
        raise ConfigError(f"{where}: 'max_count' ({max_count}) is below "
                          f"'min_count' ({min_count})")

    return Profile(
        name=str(raw["name"]),
        playlist_id=str(raw["playlist_id"]).strip(),
        rules=rules,
        min_count=min_count,
        max_count=max_count,
        rotate_after_days=_positive_int(raw, "rotate_after_days", 14, where),
        include_saved=bool(raw.get("include_saved", True)),
        saved_within_days=_positive_int(raw, "saved_within_days", 60, where),
        shows=shows,
    )


def parse_config(data: dict[str, Any]) -> AppConfig:
    if not isinstance(data, dict) or not data.get("profiles"):
        raise ConfigError("Config must contain a non-empty 'profiles' list")
    profiles = [_parse_profile(p, i) for i, p in enumerate(data["profiles"])]

    names = [p.name for p in profiles]
    if len(names) != len(set(names)):
        raise ConfigError("Profile names must be unique")

    return AppConfig(
        profiles=profiles,
        market=str(data.get("market", "IL")),
        episodes_per_show=_positive_int(data, "episodes_per_show", 50, "config"),
        saved_episodes_limit=_positive_int(data, "saved_episodes_limit", 50, "config"),
        state_file=Path(str(data.get("state_file", "state/rotation.json"))),
        rotation_memory_days=_positive_int(data, "rotation_memory_days", 60, "config"),
    )


def load_config(path: Path = Path("config.yaml")) -> AppConfig:
    if not path.exists():
        raise ConfigError(
            f"{path} not found. Copy config.example.yaml to config.yaml and edit it."
        )
    with path.open(encoding="utf-8") as fh:
        return parse_config(yaml.safe_load(fh))
