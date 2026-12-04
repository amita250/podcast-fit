"""Entry point: update every playlist defined in config.yaml.

    python -m podcast_fit.main               # update playlists
    python -m podcast_fit.main --dry-run     # show what would change, touch nothing
    python -m podcast_fit.main --profile "Commute 40-50"
    python -m podcast_fit.main --report run.md

Run order per playlist: fetch -> filter -> score -> plan -> safety checks ->
add -> remove -> re-read and verify. Any failed check stops that playlist's
writes, the other playlists still run, and the run exits non-zero so GitHub
marks it red and emails you.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import __version__
from .auth import AuthError, refresh_access_token
from .config import AppConfig, ConfigError, Profile, load_config, load_secrets
from .filters import split_candidates
from .models import Episode, format_duration
from .playlist_sync import (
    current_episodes, guard_before_write, plan_sync, verify_after_write,
)
from .report import FAIL, OK, SKIPPED, WARN, ProfileReport, RunReport
from .scoring import ScoredEpisode, affinity_by_show, rank, run_seed
from .spotify_client import SpotifyClient, SpotifyError
from .state import RotationMemory

try:
    from zoneinfo import ZoneInfo
    ISRAEL = ZoneInfo("Asia/Jerusalem")
except Exception:  # pragma: no cover - tz database missing
    ISRAEL = timezone(timedelta(hours=2))

Log = Callable[[str], None]


class Library:
    """Everything fetched from Spotify for one run; each show fetched once."""

    def __init__(self, client: SpotifyClient, episodes_per_show: int,
                 saved_limit: int):
        self._client = client
        self._per_show = episodes_per_show
        self._saved_limit = saved_limit
        self._episodes: dict[str, list[Episode]] = {}
        self._followed: list[dict] | None = None
        self._saved: list[Episode] | None = None

    def followed_shows(self) -> list[dict]:
        if self._followed is None:
            self._followed = self._client.get_followed_shows()
        return self._followed

    def saved_episodes(self) -> list[Episode]:
        if self._saved is None:
            self._saved = self._client.get_saved_episodes(self._saved_limit)
        return self._saved

    def shows_for(self, profile: Profile) -> list[dict]:
        if profile.shows == "followed":
            return self.followed_shows()
        return [self._client.get_show(show_id) for show_id in profile.shows]

    def episodes_of(self, show: dict) -> list[Episode]:
        if show["id"] not in self._episodes:
            self._episodes[show["id"]] = self._client.get_show_episodes(
                show["id"], show_name=show["name"], max_episodes=self._per_show
            )
        return self._episodes[show["id"]]

    def known(self) -> dict[str, Episode]:
        """Every episode fetched so far, by URI (saved copies win)."""
        by_uri = {e.uri: e for eps in self._episodes.values() for e in eps}
        by_uri.update({e.uri: e for e in (self._saved or [])})
        return by_uri


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def describe(ep: Episode) -> str:
    length = ep.duration_label
    if ep.is_started:
        length += f", {format_duration(ep.remaining_ms)} left"
    return f"[{length}] {ep.show_name} - {ep.name}"


def run_profile(profile: Profile, library: Library, client: SpotifyClient,
                config: AppConfig, *, today: date, now: datetime,
                memory: RotationMemory, dry_run: bool, allow_big_change: bool,
                log: Log, detail: bool) -> ProfileReport:
    rules = profile.rules
    pr = ProfileReport(profile.name, f"{rules.min_minutes:g}-{rules.max_minutes:g}")

    # Fetch and filter
    shows = library.shows_for(profile)
    show_episodes = [e for show in shows for e in library.episodes_of(show)]
    saved = []
    if profile.include_saved:
        cutoff = today - timedelta(days=profile.saved_within_days)
        saved = [e for e in library.saved_episodes()
                 if e.saved_at is not None and e.saved_at >= cutoff]
    eligible, rejected = split_candidates(show_episodes + saved, rules, today)
    pr.candidates = len(eligible) + sum(rejected.values())
    pr.rejected, pr.eligible = rejected, len(eligible)

    # Score
    ranked = rank(eligible, rules, today, affinity_by_show(show_episodes),
                  run_seed(today, profile.name))
    by_uri = {s.episode.uri: s for s in ranked}

    # Plan
    items = client.get_playlist_items(profile.playlist_id)
    known = library.known()
    states: dict[str, Episode | None] = {}
    for item in current_episodes(items):
        state = known.get(item.uri)
        if state is None:
            try:
                state = client.get_episode(item.uri.rsplit(":", 1)[-1])
            except SpotifyError:
                state = None  # unknown: kept, never removed on a guess
        states[item.uri] = state

    plan = plan_sync(
        items, [s.episode.uri for s in ranked], states,
        min_count=profile.min_count, max_count=profile.max_count, now=now,
        rotate_after_days=profile.rotate_after_days,
        recently_rotated=memory.recently_rotated(today, config.rotation_memory_days),
    )
    pr.previous, pr.finished = plan.previous, plan.finished
    pr.target, pr.size_rule = plan.target, plan.size_rule
    pr.kept, pr.removed, pr.added = len(plan.keep), plan.removal_counts, len(plan.to_add)
    pr.from_back_of_line = plan.from_back_of_line
    pr.warnings += plan.warnings

    if detail:  # local console only: titles and scores, for tuning
        log(f"\n=== {profile.name} ({pr.length_range} min) ===")
        for uri, reason in plan.removals.items():
            ep = states.get(uri)
            log(f"  - {describe(ep) if ep else uri}  ({reason})")
        for uri in plan.to_add:
            s: ScoredEpisode = by_uri[uri]
            log(f"  + {describe(s.episode)}  ({s.explain()})")

    # Safety checks before writing
    followed_count = len(shows) if profile.shows == "followed" else None
    problems = guard_before_write(plan, eligible_count=len(eligible),
                                  followed_shows=followed_count)
    if allow_big_change:
        problems = [p for p in problems if "no longer fit" not in p]
    if problems:
        pr.status, pr.error = FAIL, "; ".join(problems)
        pr.write = "skipped: safety check failed, playlist not touched"
        return pr

    if dry_run:
        pr.write = "skipped (dry run)"
    elif not plan.has_changes:
        pr.write = "skipped (no changes)"
    else:
        calls_before = client.write_calls
        # Add first, then remove: a failure in between leaves the playlist
        # too long for a moment, never empty.
        if plan.to_add:
            client.add_to_playlist(profile.playlist_id, plan.to_add)
        if plan.to_remove:
            client.remove_from_playlist(profile.playlist_id, plan.to_remove)
        memory.record(plan.rotated, today)

        problems = verify_after_write(client.get_playlist_uris(profile.playlist_id),
                                      plan, floor=profile.min_count)
        pr.write = (f"{plural(client.write_calls - calls_before, 'write call')}, "
                    f"{plural(len(plan.to_add) + len(plan.to_remove), 'item')}; verified")
        if problems:
            pr.status, pr.error = FAIL, "verify after write: " + "; ".join(problems)
            pr.write = pr.write.replace("verified", "verify FAILED")
            return pr

    if pr.warnings:
        pr.status = WARN
    return pr


def run(config: AppConfig, client: SpotifyClient, *, dry_run: bool,
        report: RunReport, only_profile: str | None = None,
        today: date | None = None, now: datetime | None = None,
        memory: RotationMemory | None = None, allow_big_change: bool = False,
        log: Log = print, detail: bool = True) -> RunReport:
    now = now or datetime.now(timezone.utc)
    today = today or now.astimezone(ISRAEL).date()
    memory = memory if memory is not None else RotationMemory()

    profiles = [p for p in config.profiles if only_profile in (None, p.name)]
    if not profiles:
        raise ConfigError(f"No profile named '{only_profile}'")

    library = Library(client, config.episodes_per_show, config.saved_episodes_limit)
    try:
        followed = (len(library.followed_shows())
                    if any(p.shows == "followed" for p in profiles) else 0)
        saved = (len(library.saved_episodes())
                 if any(p.include_saved for p in profiles) else 0)
        report.step("Fetch library", OK,
                    f"{followed} followed shows, {saved} saved episodes")
    except SpotifyError as exc:
        report.step("Fetch library", FAIL, str(exc))
        report.hints.append(hint_for(exc))
        return report

    for profile in profiles:
        try:
            pr = run_profile(profile, library, client, config, today=today, now=now,
                             memory=memory, dry_run=dry_run,
                             allow_big_change=allow_big_change, log=log, detail=detail)
        except SpotifyError as exc:
            pr = ProfileReport(profile.name,
                               f"{profile.rules.min_minutes:g}-{profile.rules.max_minutes:g}",
                               status=FAIL, error=str(exc))
            report.hints.append(hint_for(exc))
        report.profiles.append(pr)

    report.step("Spotify API", WARN if client.retries else OK,
                f"{client.calls} calls, {client.retries} retries")
    if memory.warning:
        report.step("Rotation memory", WARN, memory.warning)
    if any(p.status == FAIL and "safety" in p.write for p in report.profiles):
        report.hints.append("A safety check stopped a playlist before any change. "
                            "Read its error above; if the cause is a deliberate "
                            "config change, run once with --allow-big-change.")
    return report


def hint_for(exc: Exception) -> str:
    text = str(exc)
    if isinstance(exc, ConfigError):
        return ("Fix config.yaml (in Actions: the PODCAST_FIT_CONFIG variable) "
                "or the missing secret named above.")
    if isinstance(exc, AuthError) and "invalid_grant" in text:
        return ("The refresh token expired or was revoked (it lasts 6 months). "
                "Run `python -m podcast_fit.auth` locally and update the "
                "SPOTIFY_REFRESH_TOKEN secret.")
    if isinstance(exc, SpotifyError) and exc.status == 401:
        return "Spotify rejected the token. Re-run `python -m podcast_fit.auth`."
    if isinstance(exc, SpotifyError) and exc.status == 403:
        return ("Spotify refused access. Check that your account is in the app's "
                "User Management list and that the app owner still has Premium.")
    if isinstance(exc, SpotifyError) and exc.status == 404:
        return "A playlist or show ID in config.yaml wasn't found. Check the IDs."
    if isinstance(exc, AuthError):
        return ("Signing in to Spotify failed. Check SPOTIFY_CLIENT_ID and "
                "SPOTIFY_CLIENT_SECRET, or re-run `python -m podcast_fit.auth`.")
    return "Unexpected error; see the log artifact of this run."


def write_report(report: RunReport, path: str | None) -> None:
    text = report.to_markdown()
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    for target in filter(None, [summary, path]):
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fill Spotify playlists with episodes that fit.")
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    parser.add_argument("--dry-run", action="store_true",
                        help="print the plan without changing playlists")
    parser.add_argument("--profile", help="run only the profile with this name")
    parser.add_argument("--report", help="also write the Markdown run report here")
    parser.add_argument("--allow-big-change", action="store_true",
                        help="skip the 'too many episodes suddenly no longer fit' "
                             "check once, e.g. after changing a length range")
    args = parser.parse_args(argv)

    in_actions = os.getenv("GITHUB_ACTIONS") == "true"
    started = time.monotonic()
    report = RunReport(__version__, datetime.now(ISRAEL), args.dry_run)
    memory = RotationMemory()
    config = None

    try:
        config = load_config(args.config)
        report.step("Load config", OK, f"{len(config.profiles)} profiles")
        memory = RotationMemory.load(config.state_file)

        secrets_ = load_secrets()
        access_token, rotated = refresh_access_token(secrets_)
        if rotated:
            report.step("Token refresh", WARN, "Spotify issued a new refresh token")
            report.hints.append("Update SPOTIFY_REFRESH_TOKEN (in .env and the GitHub "
                                "secret): Spotify rotated it.")
        else:
            report.step("Token refresh", OK)

        client = SpotifyClient(access_token, market=config.market)
        run(config, client, dry_run=args.dry_run, report=report,
            only_profile=args.profile, memory=memory,
            allow_big_change=args.allow_big_change, detail=not in_actions)
    except (ConfigError, AuthError, SpotifyError) as exc:
        failed_step = ("Load config" if config is None else
                       "Token refresh" if isinstance(exc, AuthError) else "Run")
        report.step(failed_step, FAIL, str(exc))
        report.hints.append(hint_for(exc))

    if config is not None and not args.dry_run:
        memory.prune(datetime.now(ISRAEL).date(), config.rotation_memory_days)
        memory.save(config.state_file)
        report.step("Save rotation memory", OK,
                    f"{len(memory.rotated)} episodes remembered")
    elif args.dry_run:
        report.step("Save rotation memory", SKIPPED, "dry run")

    report.duration_s = time.monotonic() - started
    print()
    print(report.to_markdown())
    write_report(report, args.report)
    return 0 if report.success else 1


if __name__ == "__main__":
    sys.exit(main())
