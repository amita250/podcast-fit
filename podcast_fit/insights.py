"""A private look at your podcast library. Local only, read-only.

    python -m podcast_fit.insights            # writes reports/ and opens the page
    python -m podcast_fit.insights --no-open

Writes reports/insights.html (one self-contained page, no external requests)
and reports/shows.csv. reports/ is git-ignored: this report names your shows
and reflects your listening, so it never runs in GitHub Actions.

It only reads from Spotify; it never changes a playlist.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import statistics
import sys
import webbrowser
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from . import __version__
from .auth import AuthError, refresh_access_token
from .config import ConfigError, Profile, load_config, load_secrets
from .filters import split_candidates
from .main import ISRAEL, Library
from .models import Episode
from .scoring import show_affinity
from .spotify_client import SpotifyClient, SpotifyError

RECENT_DAYS = 90
FRESH_DAYS = 30
QUIET_DAYS = 90
LOW_COMPLETION = 0.34
MIN_STARTED_FOR_FLAG = 3
BIN_MINUTES = 5
MAX_CHART_MINUTES = 120


@dataclass
class ShowStats:
    id: str
    name: str
    description: str
    fetched: int
    recent: int                     # released in the last 90 days
    per_month: float                # release rhythm over the last 90 days
    median_minutes: float | None    # of recent episodes (all fetched if none recent)
    fit_share: dict[str, float]     # profile name -> share of recent episodes in range
    eligible_now: dict[str, int]    # profile name -> eligible right now
    fresh_unplayed: int             # <= 30 days old and not finished
    started: int
    finished: int
    affinity: float
    days_since_last: int | None
    flags: list[str] = field(default_factory=list)

    @property
    def completion(self) -> float | None:
        return self.finished / self.started if self.started else None

    @property
    def url(self) -> str:
        return f"https://open.spotify.com/show/{self.id}"


def show_stats(show: dict, episodes: Sequence[Episode], profiles: Sequence[Profile],
               today: date) -> ShowStats:
    recent = [e for e in episodes
              if (a := e.age_days(today)) is not None and a <= RECENT_DAYS]
    basis = recent or list(episodes)
    minutes = [e.duration_ms / 60000 for e in basis]

    fit_share, eligible_now = {}, {}
    for p in profiles:
        in_range = [e for e in basis if p.rules.min_ms <= e.duration_ms <= p.rules.max_ms]
        fit_share[p.name] = len(in_range) / len(basis) if basis else 0.0
        eligible, _ = split_candidates(episodes, p.rules, today)
        eligible_now[p.name] = len(eligible)

    started = sum(1 for e in episodes if e.fully_played or e.resume_position_ms > 0)
    finished = sum(1 for e in episodes if e.fully_played)
    ages = [a for e in episodes if (a := e.age_days(today)) is not None]

    stats = ShowStats(
        id=show["id"], name=show.get("name", ""),
        description=show.get("description", "") or "",
        fetched=len(episodes), recent=len(recent),
        per_month=round(len(recent) / (RECENT_DAYS / 30), 1),
        median_minutes=round(statistics.median(minutes), 1) if minutes else None,
        fit_share=fit_share, eligible_now=eligible_now,
        fresh_unplayed=sum(1 for e in episodes if not e.fully_played
                           and (a := e.age_days(today)) is not None and a <= FRESH_DAYS),
        started=started, finished=finished,
        affinity=round(show_affinity(episodes), 2),
        days_since_last=min(ages) if ages else None,
    )
    stats.flags = flags_for(stats)
    return stats


def flags_for(s: ShowStats) -> list[str]:
    flags = []
    if s.fit_share and max(s.fit_share.values()) == 0:
        flags.append("never fits a playlist (length)")
    if s.days_since_last is None or s.days_since_last > QUIET_DAYS:
        flags.append("quiet: nothing new in 90 days")
    if s.started >= MIN_STARTED_FOR_FLAG and (s.completion or 0) < LOW_COMPLETION:
        flags.append("often started, rarely finished")
    return flags


def length_histogram(episodes: Sequence[Episode], today: date) -> list[int]:
    """Counts of recent episodes per 5-minute bin, 0-120 min (last bin = 120+)."""
    bins = [0] * (MAX_CHART_MINUTES // BIN_MINUTES + 1)
    for e in episodes:
        age = e.age_days(today)
        if age is None or age > RECENT_DAYS:
            continue
        index = min(int(e.duration_ms / 60000 // BIN_MINUTES), len(bins) - 1)
        bins[index] += 1
    return bins


# ------------------------------------------------------------------ output


def write_csv(stats: Sequence[ShowStats], profiles: Sequence[Profile], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["show", "url", "episodes_per_month", "median_minutes",
                         *[f"fit_{p.name}" for p in profiles],
                         *[f"eligible_now_{p.name}" for p in profiles],
                         "fresh_unplayed", "started", "finished", "affinity", "flags"])
        for s in stats:
            writer.writerow([s.name, s.url, s.per_month, s.median_minutes,
                             *[f"{s.fit_share[p.name]:.0%}" for p in profiles],
                             *[s.eligible_now[p.name] for p in profiles],
                             s.fresh_unplayed, s.started, s.finished, s.affinity,
                             "; ".join(s.flags)])


def render_html(stats: Sequence[ShowStats], profiles: Sequence[Profile],
                overview: dict[str, str], histogram: list[int],
                generated: datetime) -> str:
    e = html.escape
    rows = []
    for s in stats:
        completion = "–" if s.completion is None else f"{s.completion:.0%}"
        cells = [
            f'<td data-v="{e(s.name.lower())}"><a href="{e(s.url)}">{e(s.name)}</a></td>',
            f'<td data-v="{s.per_month}">{s.per_month:g}</td>',
            f'<td data-v="{s.median_minutes or 0}">'
            f'{"–" if s.median_minutes is None else f"{s.median_minutes:g}"}</td>',
            *[f'<td data-v="{s.fit_share[p.name]:.3f}">{s.fit_share[p.name]:.0%}</td>'
              for p in profiles],
            *[f'<td data-v="{s.eligible_now[p.name]}">{s.eligible_now[p.name]}</td>'
              for p in profiles],
            f'<td data-v="{s.fresh_unplayed}">{s.fresh_unplayed}</td>',
            f'<td data-v="{s.completion if s.completion is not None else -1}">'
            f'{completion} <span class="muted">({s.finished}/{s.started})</span></td>',
            f'<td data-v="{s.affinity}">×{s.affinity:.2f}</td>',
            f'<td data-v="{len(s.flags)}">'
            + "".join(f'<span class="flag">{e(f)}</span>' for f in s.flags) + "</td>",
        ]
        rows.append("<tr>" + "".join(cells) + "</tr>")

    headers = ["Show", "Per month", "Median min",
               *[f"Fits<br>{e(p.name)}" for p in profiles],
               *[f"Eligible now<br>{e(p.name)}" for p in profiles],
               "Fresh, unplayed", "You finish", "Affinity", "Flags"]
    thead = "".join(f'<th data-col="{i}">{h}</th>' for i, h in enumerate(headers))

    cards = "".join(f'<div class="card"><div class="num">{e(v)}</div>'
                    f'<div class="lbl">{e(k)}</div></div>' for k, v in overview.items())

    descriptions = "".join(
        f'<details><summary>{e(s.name)}</summary><p>{e(s.description) or "<em>none</em>"}'
        f"</p></details>" for s in sorted(stats, key=lambda s: s.name.lower()))

    return _PAGE.format(
        version=e(__version__), generated=e(f"{generated:%d %b %Y, %H:%M}"),
        cards=cards, chart=_chart_svg(histogram, profiles), thead=thead,
        rows="".join(rows), descriptions=descriptions)


def _chart_svg(bins: list[int], profiles: Sequence[Profile]) -> str:
    width, height, pad_l, pad_b, pad_t = 760, 260, 36, 34, 30
    plot_w, plot_h = width - pad_l - 8, height - pad_b - pad_t
    top = max(bins) or 1
    bar_w = plot_w / len(bins)
    x_of = lambda minutes: pad_l + minutes / BIN_MINUTES * bar_w  # noqa: E731

    shades = []
    for i, p in enumerate(profiles):
        x1 = x_of(min(p.rules.min_minutes, MAX_CHART_MINUTES))
        x2 = x_of(min(p.rules.max_minutes, MAX_CHART_MINUTES))
        shades.append(
            f'<rect x="{x1:.1f}" y="{pad_t}" width="{x2 - x1:.1f}" height="{plot_h}" '
            f'class="band b{i % 3}"/><text x="{(x1 + x2) / 2:.1f}" y="{pad_t - 10}" '
            f'class="bandlbl">{html.escape(p.name)}</text>')

    bars = []
    for i, n in enumerate(bins):
        h = n / top * plot_h
        x = pad_l + i * bar_w
        label = (f"{i * BIN_MINUTES}+ min" if i == len(bins) - 1
                 else f"{i * BIN_MINUTES}-{(i + 1) * BIN_MINUTES} min")
        bars.append(f'<rect x="{x + 1:.1f}" y="{pad_t + plot_h - h:.1f}" '
                    f'width="{bar_w - 2:.1f}" height="{h:.1f}" class="bar">'
                    f"<title>{label}: {n} episodes</title></rect>")

    ticks = "".join(
        f'<text x="{x_of(m):.1f}" y="{height - 12}" class="tick">{m}</text>'
        for m in range(0, MAX_CHART_MINUTES + 1, 20))
    return (f'<svg viewBox="0 0 {width} {height}" role="img" '
            f'aria-label="Length of episodes released in the last 90 days">'
            f'{"".join(shades)}{"".join(bars)}'
            f'<line x1="{pad_l}" x2="{width - 8}" y1="{pad_t + plot_h}" '
            f'y2="{pad_t + plot_h}" class="axis"/>{ticks}'
            f'<text x="{width - 8}" y="{height - 1}" class="tick" '
            f'text-anchor="end">minutes</text>'
            f'<text x="4" y="{pad_t + 10}" class="tick">{top}</text></svg>')


_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Podcast insights</title>
<style>
:root {{ --bg:#faf8f4; --fg:#1d2433; --muted:#667085; --line:#e4e0d8;
        --bar:#2a7f7a; --b0:rgba(242,165,65,.22); --b1:rgba(42,127,122,.16);
        --b2:rgba(228,87,46,.16); --flag:#fde8e1; --flagfg:#9a3412; --card:#fff; }}
@media (prefers-color-scheme: dark) {{
  :root {{ --bg:#141821; --fg:#e8e6e1; --muted:#9aa3b2; --line:#2a3140;
          --bar:#4fb3a9; --card:#1c2230; --flag:#3b2219; --flagfg:#fdba9a; }} }}
body {{ margin:0; background:var(--bg); color:var(--fg);
       font:15px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }}
main {{ max-width:1200px; margin:0 auto; padding:32px 16px 64px; }}
h1 {{ margin:0 0 4px; font-size:28px; }} h2 {{ margin:40px 0 12px; font-size:19px; }}
.muted {{ color:var(--muted); font-size:13px; }}
.cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr));
         gap:12px; margin-top:20px; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:12px;
        padding:14px 16px; }}
.num {{ font-size:26px; font-weight:700; }} .lbl {{ color:var(--muted); font-size:13px; }}
svg {{ width:100%; height:auto; background:var(--card); border:1px solid var(--line);
      border-radius:12px; }}
.bar {{ fill:var(--bar); }} .axis {{ stroke:var(--line); }}
.tick, .bandlbl {{ fill:var(--muted); font-size:11px; }} .bandlbl {{ text-anchor:middle; }}
.band.b0 {{ fill:var(--b0); }} .band.b1 {{ fill:var(--b1); }} .band.b2 {{ fill:var(--b2); }}
.tablewrap {{ overflow-x:auto; border:1px solid var(--line); border-radius:12px;
             background:var(--card); }}
table {{ border-collapse:collapse; width:100%; font-size:13px; }}
th, td {{ padding:8px 10px; border-bottom:1px solid var(--line); text-align:left;
         vertical-align:top; }}
th {{ cursor:pointer; font-size:12px; color:var(--muted); min-width:64px;
     vertical-align:bottom; }}
td:first-child {{ white-space:nowrap; font-weight:600; }}
td:last-child {{ min-width:180px; }}
th:hover {{ color:var(--fg); }} a {{ color:inherit; }}
.flag {{ display:inline-block; background:var(--flag); color:var(--flagfg);
        border-radius:999px; padding:1px 8px; margin:0 4px 4px 0; font-size:12px; }}
details {{ border-bottom:1px solid var(--line); padding:8px 0; }}
summary {{ cursor:pointer; font-weight:600; }}
</style></head>
<body><main>
<h1>Podcast insights</h1>
<div class="muted">podcast-fit {version} · generated {generated} · private, local only</div>
<div class="cards">{cards}</div>

<h2>Episode lengths, last 90 days</h2>
<p class="muted">Shaded areas are your playlists' length ranges. Hover a bar for its count.</p>
{chart}

<h2>Your shows</h2>
<p class="muted">Click a column to sort. "You finish" = episodes you finished out of the
ones you started (from the episodes fetched). Affinity is the scoring multiplier that
comes from it.</p>
<div class="tablewrap"><table id="shows"><thead><tr>{thead}</tr></thead>
<tbody>{rows}</tbody></table></div>

<h2>Show descriptions</h2>
<p class="muted">Raw material for a future interest-areas feature.</p>
{descriptions}
</main>
<script>
document.querySelectorAll('#shows th').forEach(function (th) {{
  th.addEventListener('click', function () {{
    var col = +th.dataset.col, body = document.querySelector('#shows tbody');
    var desc = th.dataset.dir !== 'desc'; th.dataset.dir = desc ? 'desc' : 'asc';
    Array.from(body.rows).sort(function (a, b) {{
      var x = a.cells[col].dataset.v, y = b.cells[col].dataset.v;
      var nx = parseFloat(x), ny = parseFloat(y);
      var c = (isNaN(nx) || isNaN(ny)) ? x.localeCompare(y) : nx - ny;
      return desc ? -c : c;
    }}).forEach(function (r) {{ body.appendChild(r); }});
  }});
}});
</script>
</body></html>
"""


def build(library: Library, profiles: Sequence[Profile], today: date
          ) -> tuple[list[ShowStats], dict[str, str], list[int]]:
    shows = library.followed_shows()
    all_episodes: list[Episode] = []
    stats = []
    for show in shows:
        eps = library.episodes_of(show)
        all_episodes.extend(eps)
        stats.append(show_stats(show, eps, profiles, today))
    stats.sort(key=lambda s: (-s.fresh_unplayed, s.name.lower()))

    saved = library.saved_episodes()
    overview = {
        "shows followed": str(len(shows)),
        "saved episodes": str(len(saved)),
        "fresh episodes (≤30 days)": str(sum(
            1 for e in all_episodes if (a := e.age_days(today)) is not None and a <= 30)),
    }
    for p in profiles:
        eligible, _ = split_candidates(all_episodes, p.rules, today)
        overview[f"eligible now: {p.name}"] = str(len(eligible))
    return stats, overview, length_histogram(all_episodes, today)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Private insights about your podcasts.")
    parser.add_argument("--config", type=Path, default=Path("config.yaml"))
    parser.add_argument("--out", type=Path, default=Path("reports"))
    parser.add_argument("--no-open", action="store_true", help="don't open the browser")
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
        token, _ = refresh_access_token(load_secrets())
        client = SpotifyClient(token, market=config.market)
        library = Library(client, config.episodes_per_show, config.saved_episodes_limit)
        print("Fetching your library from Spotify...")
        generated = datetime.now(ISRAEL)
        stats, overview, hist = build(library, config.profiles, generated.date())
    except (ConfigError, AuthError, SpotifyError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    args.out.mkdir(parents=True, exist_ok=True)
    page = args.out / "insights.html"
    page.write_text(render_html(stats, config.profiles, overview, hist, generated),
                    encoding="utf-8")
    write_csv(stats, config.profiles, args.out / "shows.csv")
    print(f"Wrote {page} and {args.out / 'shows.csv'} ({client.calls} API calls).")
    print(json.dumps(overview, ensure_ascii=False, indent=2))
    if not args.no_open:
        webbrowser.open(page.resolve().as_uri())
    return 0


if __name__ == "__main__":
    sys.exit(main())
