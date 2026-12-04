# podcast-fit: context for Claude

## Working with the owner
- Reply in Hebrew, addressing the owner in the feminine form. Code, comments,
  README, logs and commit messages stay in English.
- The owner is a QA automation engineer: comfortable with Python, REST APIs,
  Postman and pytest. Explain the "why", skip the basics.
- She reviews every change. Prefer small, explained diffs over big rewrites,
  and add or update tests with every behavior change.
- Never open, print or edit `.env`. It holds real Spotify secrets.
- Before changing behavior, discuss it with her first; she likes to explore
  options before deciding.

## What this project is
Spotify can't filter podcasts by length. This tool keeps one Spotify playlist
per "time slot" (a 20-30 min walk, a 40-50 min commute) filled with fresh
episodes from the podcasts she follows. Runs Tue + Sat on GitHub Actions.

Sharing plan: public playlists for anyone, plus an open-source repo so
technical people can run their own copy. No public web app (Spotify dev mode
allows 5 users).

## Status
- Live on GitHub (public): github.com/amita250/podcast-fit. Actions secrets
  and the `PODCAST_FIT_CONFIG` variable are set. First real run filled both
  playlists on 2026-11-07 (version 1.1).
- Version 2.0.0 merged on 2026-12-04 (PR #1). `PODCAST_FIT_CONFIG` updated to
  `min_count`/`max_count`; a dry run passed and she ran it for real the same
  day (commute: only ~10 eligible of ~1,360 candidates; most shows don't fit
  40-50 min, so watch for "only X of Y slots filled").
- 2.0.1 (rotated episodes -> back of the line, not banned): PR on branch
  `fix/rotation-back-of-line`. Check `podcast_fit/__init__.py` on `main` to
  know whether it's merged. Not yet tagged: `v2.0.0`, `v2.0.1`.
- Locally, not yet tried: `python -m podcast_fit.insights`.
- Refresh token expires ~2027-05 (6 months after sign-in): rerun
  `python -m podcast_fit.auth`, then `gh secret set -f .env`.
- GitHub disables scheduled workflows in public repos after 60 days without
  repo activity (scheduled runs don't count); re-enable from the Actions tab.
- README.md explains how everything works; CHANGELOG.md lists every version.

## Her playlists (agreed 2026-12-04)
She listens to about one episode a day on the commute, sometimes on weekend
drives too, rarely more than 5 a week. 12 felt crowded. No walks lately,
maybe later. Between runs (Tue/Sat) the longest gap is 4 days.
- Commute 40-50: `min_count: 4`, `max_count: 7`
- Walk 20-30: `min_count: 4`, `max_count: 6` (she wants at least 4 to choose from)

## Architecture (each module does one thing; pure ones have no network)
- `models.py`: `Episode`, our own model (incl. `saved_at`).
- `filters.py` (pure): `rejection_reason` says why an episode is out; length is
  checked first so reports blame the reason that matters.
- `scoring.py` (pure): recency x affinity x jitter + saved bonus; round-robin
  over shows; started episodes after untouched ones ("last").
- `playlist_sync.py` (pure): size decision, removals with reasons (finished /
  untouched too long / no longer fits / over target), the floor, the
  pre-write guards, post-write verification.
- `spotify_client.py`: the ONLY module that knows Spotify URLs/JSON. Counts
  calls/retries. Has no method that can change playlist details or covers.
- `state.py`: rotation memory (URIs + dates only). Local: `state/rotation.json`;
  Actions: carried with actions/cache (not public).
- `report.py`: Markdown run report; counts and reasons, NEVER titles or show names.
- `main.py`: orchestration. Per profile: fetch, filter, score, plan, guard,
  add, remove, verify. `--dry-run`, `--report PATH`, `--allow-big-change`.
  Local console shows titles + score parts; in Actions (`GITHUB_ACTIONS=true`)
  it doesn't.
- `insights.py`: local-only HTML + CSV about her shows. Read-only. Never in Actions.

## Decisions made (and why)
- No topic/genre selection. Her interests vary at random (a title, a holiday,
  elections); freshness covers much of it since recent episodes are topical.
- Recency: 1.0 up to 30 days, then halves every 30 days; > 120 days out
  unless saved. Her words: "last month feels fresh, two months a bit less".
- Saved episodes: +1.0 bonus, age-exempt, only if saved within 60 days (a
  default she didn't object to).
- Affinity: (finished+1)/(started+2) mapped to 0.8-1.2.
- Jitter 0.85-1.15 seeded by date + profile name + episode id: same day, same
  picks, so a dry run matches the real run.
- Rotation: untouched (never started) 14 days in the playlist -> out. For 60
  days it waits at the back of the line (2.0.1): every other eligible episode
  goes first; it returns only if the pool is too thin. Not banned, because
  untouched != uninteresting (the first 2.0 run rotated episodes the old
  12-item playlist had no room for). Without the memory, a still-fresh one would
  come straight back next run. Started episodes are never rotated.
- Size: heard >= half -> +2; heard none -> -1; else same; clamp to
  [min_count, max_count]; first run starts at min. Stateless: the playlist
  is the state.
- Started-but-unfinished: `started_episodes: last` (she usually stops because
  she disliked the start, sometimes just the wrong mood).
- Run report = operations log, in English, no titles (public repo).

## Safety (her definition of failure: an empty playlist, or changed playlist settings)
- Add before remove. Floor = `min_count` (undo optional removals first,
  finished ones last).
- Guards before writing: 0 followed shows while the playlist has episodes;
  0 eligible; > 75% of the playlist suddenly "no longer fits". Finished and
  rotated removals are normal and don't count (a 2-week break rotates
  everything; that must not fail the run). `--allow-big-change` skips the
  75% check once, e.g. after she changes a length range.
- Verify after write. Profiles independent. Any failure -> exit 1 -> red run
  -> GitHub email.
- Tests: an end-to-end run against `FakeSpotify` asserts every request path is
  in an allow-list; `ugc-image-upload` is never in the OAuth scopes; the
  report never contains titles.

## Spotify API facts learned the hard way (2026)
- Development Mode: owner needs Premium; max 5 allow-listed users.
- Batch endpoints (`GET /episodes`, `GET /shows`) removed; fetch one by one.
- Still available: `/me/shows`, `/me/episodes` (saved, with `added_at`),
  `/shows/{id}/episodes`, `/episodes/{id}`, `/playlists/{id}/items`.
- Playlist items endpoint is `/items` (not `/tracks`); field `track` renamed
  `item`; items have `added_at`. DELETE body `{"items": [{"uri": ...}]}`.
- No genres/categories for podcasts; browse categories removed.
- "Recently played" returns tracks only, never episodes: there is no "when
  did she listen". Only `resume_point` (fully_played, position).
- `GET /search` max `limit` is 10.
- `resume_point` only appears with a user token.
- Refresh tokens expire 6 months after the original sign-in.
- Redirect URIs must match the dashboard exactly and be SAVED there;
  `localhost` is not accepted, use `127.0.0.1`.

## Ideas for later (she liked them; not now)
- A GUI with onboarding questions to tailor the system to any user.
- Interest areas, using the show descriptions the insights page collects.
- Discovery of new shows via search.
- Filling a slot with two shorter episodes.
- An RSS / Podcast Index source for a public tool.

## Commands
```bash
pytest -q                                  # all tests, no network needed
python -m podcast_fit.auth                 # one-time sign-in
python -m podcast_fit.main --dry-run       # the plan, with titles and scores
python -m podcast_fit.main                 # update playlists
python -m podcast_fit.insights             # private page about her shows
```
