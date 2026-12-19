"""Claude Code Stop hook: don't let the agent say "done" until its claims hold.

When the agent finishes a turn, Claude Code runs `provecheck hook` and
passes JSON on stdin (documented fields: session_id, transcript_path,
cwd, stop_hook_active, last_assistant_message, prompt_id ...).

  - If claims are refuted, we print {"decision": "block", "reason": ...}.
    Claude Code keeps the agent working and shows it the reason: the
    exact claims that failed and the evidence.
  - After --max-attempts blocks for the same prompt, we stop blocking and
    hand over to the person instead (a systemMessage), so the loop can
    never run forever. (Claude Code also caps consecutive blocks itself.)
  - Every run writes .provecheck/last-report.md and records history.

The hook must never break the user's session: any internal error is
reported as a message and the agent is allowed to stop.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from . import history
from . import report as fmt
from . import transcript
from .context import Options
from .repo import GitError, Repo
from .runner import STATE_DIR, filed_claims_path, gather_claims, run_check


def _state_path(root: Path, session_id: str) -> Path:
    safe = "".join(ch for ch in session_id if ch.isalnum() or ch in "-_") or "default"
    return root / STATE_DIR / "attempts" / f"{safe}.json"


def _emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj))
    sys.stdout.flush()


def handle(data: dict, max_attempts: int = 3, fail_on: str = "high", options: Options | None = None,
           use_llm: bool = False) -> dict | None:
    """Returns the JSON object to print, or None to let the agent stop silently."""
    cwd = data.get("cwd") or "."
    try:
        repo = Repo(cwd)
    except GitError:
        return None

    session = None
    tp = data.get("transcript_path")
    if tp and Path(tp).exists():
        session = transcript.read(tp)
    text = data.get("last_assistant_message") or (session.final_text if session else "")

    claims, _notes = gather_claims(text, repo.root, use_llm=use_llm)
    if not claims and not repo.changes(repo.default_base()):
        return None  # nothing claimed, nothing changed: nothing to check

    report = run_check(repo, claims, session=session, options=options or Options(mutation_budget=120), report=text)
    out_dir = repo.root / STATE_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / ".gitignore").write_text("*\n")
    (out_dir / "last-report.md").write_text(fmt.markdown(report))
    (out_dir / "last-report.json").write_text(fmt.as_json(report))
    history.record(report, source="hook")

    state_file = _state_path(repo.root, data.get("session_id", ""))
    state_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        state = json.loads(state_file.read_text())
    except (OSError, ValueError):
        state = {}
    prompt = data.get("prompt_id") or ""
    if state.get("prompt_id") != prompt:
        state = {"prompt_id": prompt, "attempts": 0}

    s = {v: report.count(v) for v in fmt.Verdict}
    summary = (f"provecheck: {s[fmt.Verdict.VERIFIED]} verified, {s[fmt.Verdict.WEAK]} weak, "
               f"{s[fmt.Verdict.REFUTED]} refuted, {len(report.findings)} finding(s). "
               f"Report: {out_dir / 'last-report.md'}")

    if not report.failed(fail_on):
        state_file.unlink(missing_ok=True)
        filed = filed_claims_path(repo.root)
        if filed.exists():
            filed.unlink()  # claims were for this turn; start fresh next time
        return {"systemMessage": summary}

    if state["attempts"] >= max_attempts:
        state_file.unlink(missing_ok=True)
        return {"systemMessage": f"{summary} Still failing after {max_attempts} attempts: please review."}

    state["attempts"] += 1
    state_file.write_text(json.dumps(state))
    return {"decision": "block", "reason": fmt.feedback_for_agent(report, state["attempts"], max_attempts)}


def main(max_attempts: int = 3, fail_on: str = "high", options: Options | None = None,
         use_llm: bool = False) -> int:
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    try:
        result = handle(data, max_attempts, fail_on, options, use_llm)
    except Exception as e:  # never break the session
        result = {"systemMessage": f"provecheck hook error (agent allowed to stop): {type(e).__name__}: {e}"}
    if result:
        _emit(result)
    return 0
