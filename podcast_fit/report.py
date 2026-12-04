"""The run report: what the script did, step by step.

An operations log, not a listening diary: it holds counts, reasons and
decisions, never episode titles or show names. It's safe to show in the
(public) GitHub Actions summary.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

OK = "ok"
WARN = "warning"
FAIL = "failed"
SKIPPED = "skipped"

_ICONS = {OK: "✅", WARN: "⚠️", FAIL: "❌", SKIPPED: "⏭️"}


@dataclass
class Step:
    name: str
    status: str
    detail: str = ""


@dataclass
class ProfileReport:
    name: str
    length_range: str
    status: str = OK
    candidates: int = 0
    rejected: Counter = field(default_factory=Counter)
    eligible: int = 0
    previous: int = 0
    finished: int = 0
    target: int = 0
    size_rule: str = ""
    kept: int = 0
    removed: Counter = field(default_factory=Counter)
    added: int = 0
    from_back_of_line: int = 0
    write: str = ""
    warnings: list[str] = field(default_factory=list)
    error: str = ""


@dataclass
class RunReport:
    version: str
    started_at: datetime
    dry_run: bool
    steps: list[Step] = field(default_factory=list)
    profiles: list[ProfileReport] = field(default_factory=list)
    duration_s: float = 0.0
    hints: list[str] = field(default_factory=list)

    @property
    def success(self) -> bool:
        return (all(s.status != FAIL for s in self.steps)
                and all(p.status != FAIL for p in self.profiles))

    def step(self, name: str, status: str, detail: str = "") -> Step:
        s = Step(name, status, detail)
        self.steps.append(s)
        return s

    # ------------------------------------------------------------ rendering

    def to_markdown(self) -> str:
        mode = "dry run" if self.dry_run else "real run"
        result = "success" if self.success else "FAILED"
        lines = [
            f"## podcast-fit {self.version}: {result}",
            "",
            f"{self.started_at:%a %d %b %Y, %H:%M} (Israel) · {mode} · "
            f"{self.duration_s:.0f}s",
            "",
            "| | Step | Details |",
            "|---|---|---|",
        ]
        for s in self.steps:
            lines.append(f"| {_ICONS[s.status]} | {s.name} | {_cell(s.detail)} |")

        for p in self.profiles:
            lines += ["", f"### {_ICONS[p.status]} {p.name} ({p.length_range} min)", ""]
            if p.error:
                lines += [f"**Error:** {p.error}", ""]
            lines += [
                f"- **Filter:** {p.candidates} candidates"
                + (f" → dropped: {_counts(p.rejected)}" if p.rejected else "")
                + f" → **{p.eligible} eligible**",
                f"- **Size:** {p.previous} in playlist, {p.finished} finished since "
                f"last run → target **{p.target}** (rule: {p.size_rule})",
                f"- **Sync:** kept {p.kept}, removed {sum(p.removed.values())}"
                + (f" ({_counts(p.removed)})" if p.removed else "")
                + f", added {p.added}"
                + (f" ({p.from_back_of_line} rotated earlier, from the back of the line)"
                   if p.from_back_of_line else ""),
            ]
            if p.write:
                lines.append(f"- **Write:** {p.write}")
            for w in p.warnings:
                lines.append(f"- ⚠️ {w}")

        if self.hints:
            lines += ["", "### What to do", ""] + [f"- {h}" for h in self.hints]
        return "\n".join(lines) + "\n"


def _counts(counter: Counter) -> str:
    return ", ".join(f"{n} {reason}" for reason, n in counter.most_common())


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")
