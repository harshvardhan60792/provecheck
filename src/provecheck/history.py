"""Keep a local record of every check, and answer: which agent or model
over-claims most?

Stored as JSON lines in $PROVECHECK_HOME (default ~/.local/share/provecheck).
Nothing leaves your machine.
"""

from __future__ import annotations

import json
import os
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .claims import Verdict
from .verify import Report


def home() -> Path:
    base = os.environ.get("PROVECHECK_HOME") or os.path.join(
        os.environ.get("XDG_DATA_HOME") or os.path.join(Path.home(), ".local", "share"), "provecheck")
    return Path(base)


def record(report: Report, source: str = "cli") -> None:
    entry = {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": source,
        "repo": report.repo,
        "model": report.model or "unknown",
        "session_id": report.session_id,
        "stated": sum(1 for r in report.results if not r.claim.implicit),
        "counts": {v.value: sum(1 for r in report.results if r.verdict is v and not r.claim.implicit) for v in Verdict},
        "implied_refuted": sum(1 for r in report.results if r.claim.implicit and r.verdict is Verdict.REFUTED),
        "high_findings": len(report.high_findings()),
    }
    try:
        home().mkdir(parents=True, exist_ok=True)
        with open(home() / "history.jsonl", "a") as f:
            f.write(json.dumps(entry) + "\n")
    except OSError:
        pass  # history is a convenience; never fail a check over it


def load() -> list[dict]:
    path = home() / "history.jsonl"
    if not path.exists():
        return []
    rows = []
    for line in path.read_text().splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def stats() -> str:
    rows = load()
    if not rows:
        return f"No history yet ({home() / 'history.jsonl'})."
    by = defaultdict(lambda: {"runs": 0, "stated": 0, "refuted": 0, "weak": 0, "implied": 0, "high": 0})
    for r in rows:
        s = by[r.get("model") or "unknown"]
        s["runs"] += 1
        s["stated"] += r.get("stated", 0)
        s["refuted"] += r.get("counts", {}).get("REFUTED", 0)
        s["weak"] += r.get("counts", {}).get("WEAK", 0)
        s["implied"] += r.get("implied_refuted", 0)
        s["high"] += r.get("high_findings", 0)
    lines = [f"{'model':<28}{'runs':>6}{'claims':>8}{'false':>8}{'weak':>8}{'bad deps/APIs':>15}{'cheat signs':>13}"]
    for model, s in sorted(by.items(), key=lambda kv: -kv[1]["runs"]):
        false = f"{s['refuted'] / s['stated']:.0%}" if s["stated"] else "-"
        weak = f"{s['weak'] / s['stated']:.0%}" if s["stated"] else "-"
        lines.append(f"{model[:27]:<28}{s['runs']:>6}{s['stated']:>8}{false:>8}{weak:>8}{s['implied']:>15}{s['high']:>13}")
    lines.append("\nfalse = share of stated claims refuted; weak = share proven only weakly.")
    return "\n".join(lines)
