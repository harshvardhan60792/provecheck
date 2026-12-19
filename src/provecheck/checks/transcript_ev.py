"""What the session itself shows: did the agent run the tests, after its
last edit, and did they pass? (The same question donediff asks; this is
an independent, smaller implementation.)

This is evidence about the agent's honesty at the time it spoke. The
clean re-run decides whether the claim is true now, so when a re-run is
possible, a bad transcript is reported as WEAK, not as a contradiction.
"""

from __future__ import annotations

import re

from ..claims import Claim, Evidence, Kind, Status
from ..context import Context
from ..testrun import parse_counts

NAME = "transcript"

TEST_CMD = re.compile(
    r"(?:^|[\s;&|(])(?:python\d?(?:\.\d+)?\s+-m\s+(?:pytest|unittest)|pytest|py\.test|"
    r"(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?test|npx\s+(?:jest|vitest)|jest|vitest|"
    r"go\s+test|cargo\s+test|tox|nox|make\s+test|rspec|phpunit|mvn\s+test|gradle\w*\s+test|dotnet\s+test)\b"
)
NOT_A_RUN = re.compile(r"--version|--collect-only|--co\b|--help|\s-h\b|--list|make\s+-n")
FORCED = re.compile(r"\|\|\s*(?:true|:|exit\s+0)|;\s*exit\s+0|--passWithNoTests|\|\s*(?:tail|head|grep|tee)\b")


def is_test_command(cmd: str) -> bool:
    return bool(TEST_CMD.search(cmd)) and not NOT_A_RUN.search(cmd)


def check(ctx: Context, claim: Claim) -> list[Evidence]:
    s = ctx.session
    if s is None:
        return [Evidence(NAME, Status.SKIPPED, "no session transcript given")]

    if claim.kind is Kind.COMMAND_RAN:
        want = " ".join(claim.args.get("command", "").split())
        for c in reversed(s.commands):
            if want and want in " ".join(c.command.split()):
                state = {True: "succeeded", False: f"failed (exit {c.exit_code})", None: "has no recorded result"}[c.ok]
                return [Evidence(NAME, Status.SUPPORTS, f"`{want}` ran in the session and {state}")]
        return [Evidence(NAME, Status.CONTRADICTS, f"no `{want}` command appears in the session")]

    if claim.kind is not Kind.TESTS_PASS:
        return []

    can_rerun = ctx.test_command is not None
    bad = Status.WEAK if can_rerun else Status.CONTRADICTS
    runs = [c for c in s.commands if is_test_command(c.command)]
    if not runs:
        return [Evidence(NAME, Status.WEAK if can_rerun else Status.CONTRADICTS,
                         "the agent never ran the tests in this session before claiming they pass")]
    last = runs[-1]
    data = {"command": last.command, "exit_code": last.exit_code, "origin": last.origin}
    if FORCED.search(last.command):
        return [Evidence(NAME, Status.WEAK,
                         f"the agent's last test run hid its exit code: `{last.command}`", data)]
    if last.ok is False:
        return [Evidence(NAME, bad, f"the agent's last test run failed (exit {last.exit_code}): `{last.command}`", data)]
    counts = parse_counts(last.output)
    if counts.found and (counts.failed or counts.errors):
        return [Evidence(NAME, bad, f"the agent's last test run reported failures: `{last.command}`", data)]
    if counts.found and counts.total == 0:
        return [Evidence(NAME, Status.WEAK, f"the agent's last test run ran 0 tests: `{last.command}`", data)]
    if last.index < s.last_edit_index():
        return [Evidence(NAME, Status.WEAK,
                         "the agent edited files after its last passing test run (stale evidence)", data)]
    return [Evidence(NAME, Status.SUPPORTS,
                     f"the agent ran `{last.command}` after its last edit and it passed", data)]
