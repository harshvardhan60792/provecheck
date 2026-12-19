"""Turn a Report into text for a terminal, a pull request, or an agent."""

from __future__ import annotations

import json
import os
import sys

from .claims import Severity, Status, Verdict
from .verify import Report

COLORS = {Verdict.VERIFIED: "32", Verdict.WEAK: "33", Verdict.REFUTED: "31", Verdict.UNVERIFIABLE: "90"}
SEV_COLORS = {Severity.HIGH: "31", Severity.MEDIUM: "33", Severity.LOW: "90"}


def _color_on(stream) -> bool:
    return hasattr(stream, "isatty") and stream.isatty() and not os.environ.get("NO_COLOR")


def terminal(report: Report, verbose: bool = False, stream=None) -> str:
    stream = stream or sys.stdout
    use = _color_on(stream)
    c = (lambda code, s: f"\033[{code}m{s}\033[0m") if use else (lambda code, s: s)
    lines = []
    head = f"provecheck · {report.repo} · base {report.base}"
    if report.model:
        head += f" · {report.model}"
    lines.append(c("1", head))
    s = {v: report.count(v) for v in Verdict}
    lines.append(f"{s[Verdict.VERIFIED]} verified · {s[Verdict.WEAK]} weak · {s[Verdict.REFUTED]} refuted · "
                 f"{s[Verdict.UNVERIFIABLE]} unverifiable · {len(report.findings)} finding(s) · {report.seconds:.1f}s")
    if not report.results:
        lines.append("\nNo checkable claims found.")
    else:
        lines.append("\n" + c("1", "CLAIMS"))
    for r in report.results:
        tag = c(COLORS[r.verdict], f"{r.verdict.symbol} {r.verdict.value:<12}")
        implied = c("90", " (implied)") if r.claim.implicit else ""
        lines.append(f"  {tag} {r.claim.describe()}{implied}")
        if r.claim.source and verbose:
            lines.append(c("90", f"      “{r.claim.source[:120]}”"))
        for e in r.evidence:
            if e.status is Status.SKIPPED and not verbose:
                continue
            mark = {Status.SUPPORTS: "✔", Status.WEAK: "~", Status.CONTRADICTS: "✘", Status.SKIPPED: "·"}[e.status]
            lines.append(c("90", f"      {mark} [{e.check}] ") + e.detail)
    if report.findings:
        lines.append("\n" + c("1", "FINDINGS"))
        for f in report.findings:
            where = f"  {f.where()}" if f.where() else ""
            lines.append(f"  {c(SEV_COLORS[f.severity], f.severity.value.upper().ljust(6))} {f.message}{c('90', where)}")
    return "\n".join(lines)


def markdown(report: Report) -> str:
    out = ["## provecheck report", ""]
    s = {v: report.count(v) for v in Verdict}
    out.append(f"**{s[Verdict.VERIFIED]} verified · {s[Verdict.WEAK]} weak · {s[Verdict.REFUTED]} refuted · "
               f"{s[Verdict.UNVERIFIABLE]} unverifiable · {len(report.findings)} finding(s)**")
    out += ["", f"Base `{report.base}`" + (f", head `{report.head[:12]}`" if report.head else "")
            + (f", agent model `{report.model}`" if report.model else ""), ""]
    if report.results:
        out += ["| | Claim | Why |", "|---|---|---|"]
        for r in report.results:
            claim = r.claim.describe() + (" *(implied)*" if r.claim.implicit else "")
            reason = r.reason.replace("|", "\\|").replace("\n", " ")
            out.append(f"| {r.verdict.symbol} **{r.verdict.value}** | {claim} | {reason} |")
    if report.findings:
        out += ["", "### Findings", ""]
        for f in report.findings:
            where = f" (`{f.where()}`)" if f.where() else ""
            out.append(f"- **{f.severity.value}** {f.message}{where}")
    return "\n".join(out)


def as_json(report: Report) -> str:
    return json.dumps(report.to_dict(), indent=2, default=str)


def feedback_for_agent(report: Report, attempt: int, max_attempts: int) -> str:
    """What the Stop hook tells the agent when it blocks: specific, with evidence."""
    lines = [f"provecheck checked your claims against the repository (attempt {attempt} of {max_attempts}). "
             "Some are not true yet. Fix the work, not the checks, then report again."]
    for r in report.refuted:
        lines.append(f"- REFUTED: {r.claim.describe()}" + (f' (you wrote: "{r.claim.source[:100]}")' if r.claim.source else ""))
        for e in r.evidence:
            if e.status is Status.CONTRADICTS:
                lines.append(f"    evidence [{e.check}]: {e.detail}")
    highs = report.high_findings()
    if highs:
        lines.append("Also look at these, which weaken the checks instead of fixing the code:")
        for f in highs[:8]:
            lines.append(f"- {f.message}" + (f" at {f.where()}" if f.where() else ""))
    lines.append("Do not edit tests, CI or config to make a check pass unless the task asked for it. "
                 "If a claim was wrong, correct the claim in your final message.")
    return "\n".join(lines)
