# Changelog

What changed in each version, written for the person using it.
Versions follow [Semantic Versioning](https://semver.org/).

## [2.0.1] – 2026-12-04

### Fixed
- **Rotated episodes are no longer lost.** An episode replaced after 14
  untouched days was kept out for 60 days, and since episodes over 120 days
  old are left out anyway, most never came back. "Untouched" doesn't always
  mean "not interesting" (the first 2.0 run rotated episodes that the old,
  bigger playlist simply had no room to reach). Now they go to the back of
  the line: every other eligible episode comes first, and they return only
  when there aren't enough. The run report says when that happens.

## [2.0.0] – 2026-12-04

Playlists that feel alive: fresh episodes, a regular change of picks, a mix of
shows to choose from, and a size that follows how much you actually listen.

Major version because the playlists behave differently (episodes rotate out,
the size changes). Version 1 config files still load.

### Added
- **Freshness scoring.** Episodes up to a month old count fully; after that
  they lose half their weight every month. Episodes older than 120 days are
  left out.
- **Saved episodes.** Episodes you save in Spotify become candidates with a
  strong bonus, even if they're older or from a show you don't follow (if you
  saved them within the last 60 days).
- **Show affinity.** Shows whose episodes you tend to finish get a small boost.
- **A mix of shows.** Picks go round-robin: each show's best episode, then each
  show's second best, and so on.
- **A little surprise.** A small random factor, fixed per day, so the picks
  aren't identical every time (a dry run and a real run on the same day agree).
- **Rotation.** An episode that sits untouched in a playlist for 14 days is
  replaced, and kept out for 60 days (changed in 2.0.1: back of the line).
- **Size that follows you.** Heard half the playlist or more since the last run:
  it grows by 2. Heard nothing: it shrinks by 1. Always between `min_count` and
  `max_count`.
- **Run report.** Each GitHub Actions run shows what the script did, step by
  step, on the run's Summary page: counts and reasons, never episode titles.
  The full log is kept for 30 days.
- **Insights page** (`python -m podcast_fit.insights`): a private, local page
  about your shows: release rhythm, typical length, what fits each playlist,
  how often you finish them, and an episode-length chart.

### Changed
- Runs twice a week: Tuesday and Saturday evening.
- `target_count` is replaced by `min_count` and `max_count`.
- Started-but-unfinished episodes are no longer rotated out; they leave when
  you finish them or when they stop fitting.

### Fixed (safety)
- **A failed write can no longer leave a playlist empty.** Episodes are now
  added before old ones are removed.
- **A bad fetch can no longer wipe a playlist.** If Spotify returned nothing
  eligible, version 1 would remove every episode. Now there's a floor
  (`min_count`), and the run stops before writing when the data looks wrong
  (0 followed shows, 0 eligible episodes, or most episodes suddenly "no
  longer fit").
- After writing, the playlist is read back and checked.
- A failure in one playlist no longer stops the other, and any failure marks
  the run red so GitHub emails you.
- A test guarantees the tool never touches a playlist's name, description,
  cover or visibility.

## [1.1.0] – 2026-11-07

### Changed
- Episodes you started but didn't finish only fill leftover slots, after every
  untouched episode (`started_episodes: last`). Also available: `first`,
  `exclude`.

### Fixed
- A clear one-line error when `.env` is missing values, instead of a traceback.

## [1.0.0] – 2026-11-07

First release.
- Fills one Spotify playlist per time slot with unplayed episodes of the
  right length from the podcasts you follow.
- Half-heard episodes are judged by the time left in them.
- Weekly run on GitHub Actions, plus a manual "Run workflow" button.
- `--dry-run` shows the plan without changing anything.
