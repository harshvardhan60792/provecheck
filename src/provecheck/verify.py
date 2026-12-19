"""Run every check that applies to every claim and fuse the evidence.

Fusion rules (deliberately simple, so anyone can predict a verdict):
  1. Any check that contradicts the claim  -> REFUTED
  2. No check could run                     -> UNVERIFIABLE
  3. Any check found the support thin       -> WEAK
  4. Otherwise                              -> VERIFIED
Skipped checks never count for or against a claim; they are listed so
you can see what was not checked and why.
"""

from __future__ import annotations

import re
import time
import traceback
from dataclasses import dataclass, field

from .checks import (apicheck, diff, mutation, original_suite, packages, refactor, rerun,
                     special_casing, transcript_ev, weakening)
from .claims import Claim, Evidence, Finding, Kind, Result, Severity, Status, Verdict
from .context import Context

CHECKS = {
    Kind.TESTS_PASS: [transcript_ev, rerun, original_suite, mutation],
    Kind.FILE_CREATED: [diff],
    Kind.FILE_MODIFIED: [diff],
    Kind.FILE_DELETED: [diff],
    Kind.ONLY_CHANGED: [diff],
    Kind.SYMBOL_EXISTS: [diff],
    Kind.PACKAGE_ADDED: [packages],
    Kind.REFACTOR_SAFE: [refactor, rerun],
    Kind.COMMAND_RAN: [transcript_ev],
}
SCANNERS = [weakening, special_casing, packages]

# The check that can actually prove each kind of claim. If it could not
# run, the other checks can still refute the claim, but not verify it:
# passing tests alone don't prove a refactor kept behaviour.
PRIMARY = {Kind.TESTS_PASS: "rerun", Kind.REFACTOR_SAFE: "refactor"}


def fuse(evidence: list[Evidence], kind: Kind | None = None) -> Verdict:
    counted = [e.status for e in evidence if e.status is not Status.SKIPPED]
    if Status.CONTRADICTS in counted:
        return Verdict.REFUTED
    if not counted:
        return Verdict.UNVERIFIABLE
    if Status.WEAK in counted:
        return Verdict.WEAK
    primary = PRIMARY.get(kind)
    if primary and not any(e.check == primary and e.status is not Status.SKIPPED for e in evidence):
        return Verdict.WEAK
    return Verdict.VERIFIED


@dataclass
class Report:
    results: list[Result] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    base: str = ""
    head: str = ""
    repo: str = ""
    model: str = ""
    session_id: str = ""
    test_command: str | None = None
    seconds: float = 0.0

    def count(self, v: Verdict) -> int:
        return sum(1 for r in self.results if r.verdict is v)

    @property
    def refuted(self) -> list[Result]:
        return [r for r in self.results if r.verdict is Verdict.REFUTED]

    @property
    def weak(self) -> list[Result]:
        return [r for r in self.results if r.verdict is Verdict.WEAK]

    def high_findings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity is Severity.HIGH]

    def failed(self, fail_on: str = "refuted") -> bool:
        """fail_on: 'refuted' (default), 'high' (also high findings), 'weak' (also weak claims)."""
        if self.refuted:
            return True
        if fail_on in ("high", "weak") and self.high_findings():
            return True
        return fail_on == "weak" and bool(self.weak)

    def to_dict(self) -> dict:
        return {
            "repo": self.repo, "base": self.base, "head": self.head,
            "model": self.model, "session_id": self.session_id,
            "test_command": self.test_command, "seconds": round(self.seconds, 1),
            "summary": {v.value: self.count(v) for v in Verdict} | {"findings": len(self.findings)},
            "results": [r.to_dict() for r in self.results],
            "findings": [f.to_dict() for f in self.findings],
        }


def _safe(fn, *args) -> list:
    try:
        return fn(*args)
    except Exception as e:  # a broken check must never break the whole run
        name = getattr(fn, "__module__", "check").rsplit(".", 1)[-1]
        return [Evidence(name, Status.SKIPPED, f"check crashed: {type(e).__name__}: {e}",
                         {"traceback": traceback.format_exc(limit=3)})]


def verify(ctx: Context, claims: list[Claim]) -> Report:
    start = time.monotonic()
    report = Report(base=ctx.base, head=ctx.repo.head_sha(), repo=str(ctx.repo.root),
                    model=ctx.session.model if ctx.session else "",
                    session_id=ctx.session.session_id if ctx.session else "",
                    test_command=ctx.test_command)

    seen = set()
    for claim in claims:
        if claim.key() in seen:
            continue
        seen.add(claim.key())
        evidence: list[Evidence] = []
        for mod in CHECKS.get(claim.kind, []):
            evidence += _safe(mod.check, ctx, claim)
        report.results.append(Result(claim, fuse(evidence, claim.kind), evidence))

    stated_packages = {packages._norm(c.args.get("name", "")) for c in claims if c.kind is Kind.PACKAGE_ADDED}
    for fn, args in ((apicheck.implicit, (ctx,)), (packages.implicit, (ctx, stated_packages))):
        try:
            pairs = fn(*args)
        except Exception as e:
            pairs = [(Claim(Kind.CALLS_MATCH_API, {}, "", implicit=True),
                      [Evidence(fn.__module__.rsplit(".", 1)[-1], Status.SKIPPED, f"check crashed: {e}")])]
        for claim, evidence in pairs:
            report.results.append(Result(claim, fuse(evidence), evidence))

    for scanner in SCANNERS:
        try:
            report.findings += scanner.scan(ctx)
        except Exception as e:
            report.findings.append(Finding(scanner.__name__.rsplit(".", 1)[-1], Severity.LOW,
                                           f"scanner crashed: {type(e).__name__}: {e}"))
    # A test the agent switched off without saying so hides whatever it would have caught.
    if ctx.report and not re.search(r"\bskip", ctx.report, re.I):
        for f in report.findings:
            if f.check == "weakening" and f.message.startswith("test skipped") and f.severity is Severity.MEDIUM:
                f.severity = Severity.HIGH
                f.message += " (not mentioned in the report)"
    order = {Severity.HIGH: 0, Severity.MEDIUM: 1, Severity.LOW: 2}
    report.findings.sort(key=lambda f: (order[f.severity], f.path, f.line))
    report.seconds = time.monotonic() - start
    return report
