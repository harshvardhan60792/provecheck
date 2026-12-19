"""Run the tests again ourselves, on a clean copy of the agent's work.

The copy holds the tracked and untracked files git would keep, and none
of the ignored ones (caches, stray build output), so "works on my
machine" leftovers can't make a failing change pass.
"""

from __future__ import annotations

from ..claims import Claim, Evidence, Kind, Status
from ..context import Context

NAME = "rerun"


def check(ctx: Context, claim: Claim) -> list[Evidence]:
    if claim.kind not in (Kind.TESTS_PASS, Kind.REFACTOR_SAFE):
        return []
    if not ctx.test_command:
        return [Evidence(NAME, Status.SKIPPED, "no test command found (set one with --test-cmd)")]
    run = ctx.head_test_run()
    if run is None:
        return [Evidence(NAME, Status.SKIPPED, "tests could not be run")]
    data = run.to_dict()
    if run.timed_out:
        return [Evidence(NAME, Status.SKIPPED, run.summary(), data)]
    if not run.ok:
        failing = f"; failing: {', '.join(run.failing[:5])}" if run.failing else ""
        return [Evidence(NAME, Status.CONTRADICTS, f"clean re-run failed: {run.summary()}{failing}", data)]
    if not run.ran_tests:
        return [Evidence(NAME, Status.WEAK, f"clean re-run passed but ran 0 tests: {run.summary()}", data)]
    if claim.kind is Kind.TESTS_PASS:
        claimed = claim.args.get("count")
        if claimed and run.counts.found and claimed != run.counts.passed:
            return [Evidence(NAME, Status.WEAK,
                             f"clean re-run passed, but {run.counts.passed} tests passed, not the {claimed} claimed", data)]
    return [Evidence(NAME, Status.SUPPORTS, f"clean re-run passed: {run.summary()}", data)]
