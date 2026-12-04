# podcast-fit

Spotify won't let you filter podcasts by length. podcast-fit keeps one
playlist per time slot (say, 20–30 minutes for a walk and 40–50 for a commute)
filled with fresh episodes from the podcasts you follow.

It runs twice a week on GitHub Actions, rotates episodes you don't get to,
and grows or shrinks each playlist to match how much you actually listen.

Current version: **2.0.1**. See [Versions](#versions).

## How it works

Every run (Tuesday and Saturday evening) does this for each playlist:

1. **Fetch.** Read the podcasts you follow, their latest 50 episodes each, and
   the episodes you saved in Spotify.
2. **Filter.** Keep episodes that are the right length, not finished, playable
   in your country, and not older than 120 days. A half-heard episode is judged
   by the time left in it. Saved episodes may be older.
3. **Score.** Give each remaining episode a score (below).
4. **Mix.** Order them round-robin across shows: every show's best episode,
   then every show's second best, and so on, so the playlist offers a variety
   of titles to pick from. Episodes you started but didn't finish come after
   all untouched ones: a second chance, only if there's room.
5. **Decide the size.** Look at how many of the playlist's episodes you
   finished since the last run:
   - half or more → the playlist **grows by 2**
   - none → it **shrinks by 1**
   - in between → it stays the same

   Always between `min_count` and `max_count`. It grows fast and shrinks
   slowly, so one quiet week doesn't take your choices away.
6. **Sync.** Remove episodes you finished, episodes that sat **untouched for
   14 days** (for the next 60 days they go to the back of the line: they
   come back only if there aren't enough other episodes), and episodes that no
   longer fit. Fill the free slots from the top of the mix. Songs or anything
   else you add by hand are never touched.
7. **Safety checks** (below), then write, then read the playlist back and
   verify it.

### The score

```
score = recency × affinity × jitter + saved bonus
```

**Recency** is the biggest factor. A month-old episode still feels fresh;
after that, an episode loses half its weight every month:

| Episode age | Recency |
|---|---|
| 0–30 days | 1.00 |
| 45 days | 0.71 |
| 60 days | 0.50 |
| 90 days | 0.25 |
| 120 days | 0.13 |
| over 120 days | left out (unless saved) |

**Affinity** (0.8–1.2) comes from your own history: of the episodes of this
show you started, how many did you finish? No history means 1.0.

**Jitter** (0.85–1.15) is a small random factor so the picks aren't the same
every time. It's fixed for a given day and playlist, so a dry run and a real
run on the same day pick the same episodes.

**Saved bonus** (+1.0) for episodes you saved yourself.

**Example.** An episode released 45 days ago, from a show you usually finish
(affinity 1.10), with today's jitter 0.95, not saved:
`0.71 × 1.10 × 0.95 = 0.74`. A brand-new episode from a show with no history
and jitter 1.02 scores `1.00 × 1.00 × 1.02 = 1.02` and comes first.

### Safety

A run never leaves a playlist empty, and never touches a playlist's name,
description, cover or visibility.

- New episodes are **added before** old ones are removed, so a failure in
  between leaves the playlist a bit long, never empty.
- A playlist never drops below its `min_count`. If there aren't enough
  replacements, the run removes less.
- The run **stops before writing** if the data looks wrong: Spotify returns 0
  followed shows, 0 episodes are eligible, or more than 75% of the playlist
  suddenly "no longer fits". (Finished and rotated episodes don't count: those
  are normal. If you just changed a length range on purpose, run once with
  `--allow-big-change`.)
- After writing, the playlist is read back and compared with the plan.
- Each playlist runs independently. Any failure marks the run red, and GitHub
  emails you.
- The client only knows the playlist **items** endpoint, and a test fails if
  any other playlist endpoint is ever called.

## Setup

You need Python 3.10+ and **Spotify Premium** (Spotify requires it for
developer apps).

### 1. Create a Spotify app

1. Go to the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) → **Create app**.
2. Redirect URI: `http://127.0.0.1:8888/callback` (Spotify doesn't accept
   `localhost`). Click **Add**, then **Save** at the bottom of the page.
3. Tick **Web API**, save.
4. From **Settings**, copy the Client ID and Client Secret.

### 2. Install

```bash
git clone https://github.com/<you>/podcast-fit.git
cd podcast-fit
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # then fill in client ID and secret
cp config.example.yaml config.yaml
```

### 3. Sign in once

```bash
python -m podcast_fit.auth
```

A browser opens. Approve, and your refresh token is saved to `.env`.

### 4. Create playlists and configure

Create an empty playlist in Spotify for each slot, copy its ID from the share
link (`open.spotify.com/playlist/<ID>`), and put it in `config.yaml`.

### 5. Run

```bash
python -m podcast_fit.main --dry-run   # see what would change, with scores
python -m podcast_fit.main             # do it
python -m podcast_fit.insights         # a private page about your podcasts
```

## Configuration

Top level of `config.yaml`:

| Option | Default | Meaning |
|---|---|---|
| `market` | `IL` | Country code used to check which episodes are playable |
| `episodes_per_show` | `50` | How many recent episodes to scan in each show |
| `saved_episodes_limit` | `50` | How many of your saved episodes to read |
| `rotation_memory_days` | `60` | How long a rotated-out episode stays at the back of the line |
| `state_file` | `state/rotation.json` | Where that memory is kept |

Per profile (one profile = one playlist):

| Option | Default | Meaning |
|---|---|---|
| `name`, `playlist_id` | required | |
| `min_minutes`, `max_minutes` | required | Length range, inclusive |
| `min_count`, `max_count` | `4`, `7` | Size range. `min_count` is also the safety floor |
| `shows` | `followed` | Or a list of show IDs |
| `max_age_days` | `120` | Older episodes are left out (saved ones are exempt) |
| `rotate_after_days` | `14` | Untouched this long in the playlist → replaced |
| `include_saved` | `true` | Use your saved episodes, with a bonus |
| `saved_within_days` | `60` | Only episodes saved this recently |
| `started_episodes` | `last` | `last`, `first` or `exclude` |
| `use_remaining_time` | `true` | Judge half-heard episodes by time left |
| `include_played` | `false` | Allow finished episodes |
| `max_per_show` | none | Hard cap per show |
| `languages` | any | e.g. `["he", "en"]` |

A version 1 `target_count: N` still works and means a fixed size of N.

## GitHub Actions

`.github/workflows/update_playlists.yml` runs every **Tuesday and Saturday at
18:00 UTC** (20:00 in Israel in winter) and can be started by hand: **Actions →
Update playlists → Run workflow** (tick *dry run* to only see the plan).

In your repo, under **Settings → Secrets and variables → Actions**:

| Type | Name | Value |
|---|---|---|
| Secret | `SPOTIFY_CLIENT_ID` | from the dashboard |
| Secret | `SPOTIFY_CLIENT_SECRET` | from the dashboard |
| Secret | `SPOTIFY_REFRESH_TOKEN` | from your `.env` after step 3 |
| Variable | `PODCAST_FIT_CONFIG` | the full contents of your `config.yaml` |

**Reading a run.** Open the run in the Actions tab; the **Summary** shows the
run report: each step with its status, and per playlist the filter counts,
the size decision, what was kept, removed (and why) and added, and any
warning. It contains counts and reasons only, never episode titles or show
names, because Actions output of a public repo is public. The full log is
attached to the run for 30 days.

The rotation memory (episode IDs only) is carried between runs in the Actions
cache, which isn't public.

**Every six months** Spotify expires the refresh token. The run report will
say so: run step 3 again and update the secret (`gh secret set -f .env`).

**After 60 days without a commit**, GitHub pauses scheduled workflows in a
public repo (the scheduled runs themselves don't count as activity). If the
playlists stop updating, re-enable the workflow from the Actions tab.

## Insights (local only)

```bash
python -m podcast_fit.insights
```

Opens a private page in your browser (saved in `reports/`, which isn't
committed): how often each show releases, its typical length, what share of
its episodes fit each playlist, how many are fresh, how often you finish it,
flags for shows that never fit or went quiet, an episode-length chart with
your playlists' ranges marked, and every show's description. It only reads
from Spotify.

## Limits worth knowing

- A Spotify app in Development Mode can be used by up to 5 people you add
  under **User Management** in the dashboard. To share more widely, share the
  repo (everyone runs their own app) or make your playlists public.
- Spotify doesn't tell apps *when* you listened to an episode, only where you
  stopped. That's why rotation counts days in the playlist.
- Spotify has no genres or categories for podcasts.
- Spotify sometimes rotates the refresh token. The run report will tell you
  to update the secret.

## Project layout

```
podcast_fit/
  models.py          Episode: our own data model, independent of Spotify's JSON
  filters.py         which episodes may go in, and why not (pure)
  scoring.py         recency, affinity, jitter, saved bonus, round-robin (pure)
  playlist_sync.py   size, rotation, removals, floor, safety checks (pure)
  spotify_client.py  every Spotify API call
  state.py           memory of rotated episodes
  report.py          the run report (no titles)
  insights.py        the local insights page
  auth.py            one-time sign-in and token refresh
  config.py          loads config.yaml and secrets
  main.py            ties it together
tests/               pytest suite; runs without network or secrets
```

Run the tests with `pytest`.

## Versions

- **2.0.1** – rotated episodes go to the back of the line instead of being
  kept out, so a thin pool doesn't lose good episodes.
- **2.0.0** – fresh-first scoring, saved episodes, a mix of shows, rotation,
  self-adjusting size, run report, insights page, safety checks, twice a week.
- **1.1.0** – started episodes only fill leftover slots; clearer setup errors.
- **1.0.0** – first release: length-based playlists, weekly.

Details in [CHANGELOG.md](CHANGELOG.md).
