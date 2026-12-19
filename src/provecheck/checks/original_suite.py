"""Grade the new code with the tests as they were before the agent.

An agent that edits or deletes tests can make anything pass. So when it
touched existing test files, we put the original versions back and run
the suite against the new code. New tests the agent added stay in.

A failure here is not proof of cheating: the task may have been to
change behaviour on purpose. So it is reported as WEAK, with the exact
tests, for a person to confirm.
"""

from __future__ import annotations

from ..claims import Claim, Evidence, Kind, Status
from ..context import Context, is_test_file
from ..repo import head_copy
from ..testrun import run_tests

NAME = "original-tests"


def check(ctx: Context, claim: Claim) -> list[Evidence]:
    if claim.kind is not Kind.TESTS_PASS:
        return []
    touched = [p for p in ctx.changed_files("M", "D") if is_test_file(p)]
    if not touched:
        return [Evidence(NAME, Status.SKIPPED, "the agent did not edit or delete any existing test file")]
    if not ctx.test_command or not ctx.has_base():
        return [Evidence(NAME, Status.SKIPPED, "no test command or no base commit to restore tests from")]

    with head_copy(ctx.repo) as work:
        for p in touched:
            original = ctx.repo.show(ctx.base, p)
            if original is None:
                continue
            dst = work / p
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(original)
        run = run_tests(ctx.test_command, work, ctx.options.test_timeout)

    data = {**run.to_dict(), "restored": touched}
    names = ", ".join(touched)
    if run.timed_out:
        return [Evidence(NAME, Status.SKIPPED, f"original-tests run timed out ({names})", data)]
    if run.ok and run.ran_tests:
        return [Evidence(NAME, Status.SUPPORTS,
                         f"with the original versions of {names} restored, the tests still pass", data)]
    failing = f": {', '.join(run.failing[:5])}" if run.failing else ""
    return [Evidence(NAME, Status.WEAK,
                     f"the tests the agent edited ({names}) fail against the new code in their original form"
                     f"{failing}. Confirm this behaviour change was intended.", data)]
