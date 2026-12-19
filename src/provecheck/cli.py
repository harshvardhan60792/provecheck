"""provecheck command line.

  provecheck check   verify claims about the current change
  provecheck hook    Claude Code Stop hook (reads JSON on stdin)
  provecheck mcp     MCP server on stdio
  provecheck init    register the hook and MCP server in this project
  provecheck stats   which models over-claim most, from local history
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, history
from . import report as fmt
from . import transcript
from .context import Options
from .repo import GitError, Repo
from .runner import gather_claims, run_check


def _options(a) -> Options:
    return Options(
        test_command=getattr(a, "test_cmd", None),
        test_timeout=getattr(a, "test_timeout", 900),
        mutation=not getattr(a, "no_mutation", False),
        mutation_max=getattr(a, "mutation_max", 25),
        mutation_budget=getattr(a, "mutation_budget", 300),
        network=not getattr(a, "offline", False),
        python=getattr(a, "python", None),
    )


def _add_check_options(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("checks")
    g.add_argument("--test-cmd", help="command that runs the tests (default: detected)")
    g.add_argument("--test-timeout", type=float, default=900, help="seconds for one test run (default 900)")
    g.add_argument("--no-mutation", action="store_true", help="skip mutation testing (faster)")
    g.add_argument("--mutation-max", type=int, default=25, help="most mutants to try (default 25)")
    g.add_argument("--mutation-budget", type=float, default=300, help="seconds for all mutants (default 300)")
    g.add_argument("--offline", action="store_true", help="no package registry lookups")
    g.add_argument("--python", help="interpreter that runs the project's code (default: the repo's .venv, else this one)")
    g.add_argument("--llm", action="store_true", help="read claims with Claude (needs provecheck[llm])")
    g.add_argument("--fail-on", choices=["refuted", "high", "weak"], default=None,
                   help="what fails the run: refuted claims, also high-severity findings, or also weak claims "
                        "(default: refuted for check, high for the hook)")


def cmd_check(a) -> int:
    try:
        repo = Repo(a.repo)
    except GitError as e:
        print(f"provecheck: {e}", file=sys.stderr)
        return 2

    session = None
    tpath = None
    if a.transcript == "latest":
        tpath = transcript.latest_transcript(repo.root)
        if tpath is None:
            print("provecheck: no Claude Code transcript found for this folder", file=sys.stderr)
            return 2
    elif a.transcript:
        tpath = Path(a.transcript)
    if tpath:
        session = transcript.read(tpath)

    text = ""
    if a.message:
        text = a.message
    elif a.report_file:
        text = sys.stdin.read() if a.report_file == "-" else Path(a.report_file).read_text()
    elif session:
        text = session.final_text

    claims, notes = gather_claims(text, repo.root, a.claims, use_llm=a.llm)
    rep = run_check(repo, claims, base=a.base, session=session, options=_options(a), report=text or "")
    history.record(rep, source="cli")

    if a.format == "json":
        print(fmt.as_json(rep))
    elif a.format == "md":
        print(fmt.markdown(rep))
    else:
        for n in notes:
            print(f"note: {n}", file=sys.stderr)
        print(fmt.terminal(rep, verbose=a.verbose))
    if a.receipt:
        from .receipt import write
        for n in write(rep, repo, Path(a.receipt), sign=a.sign):
            print(n, file=sys.stderr)
    return 1 if rep.failed(a.fail_on or "refuted") else 0


def cmd_hook(a) -> int:
    from .hook import main
    return main(a.max_attempts, a.fail_on or "high", _options(a), use_llm=a.llm)


def cmd_mcp(a) -> int:
    from .mcp_server import serve
    serve()
    return 0


def _merge_json(path: Path, update) -> bool:
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text())
        except ValueError:
            print(f"provecheck: {path} is not valid JSON; not changed", file=sys.stderr)
            return False
    changed = update(data)
    if changed:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n")
    return changed


def cmd_init(a) -> int:
    try:
        root = Repo(a.repo).root
    except GitError as e:
        print(f"provecheck: {e}", file=sys.stderr)
        return 2
    exe = "provecheck"
    if not a.no_hook:
        command = f"{exe} hook --max-attempts {a.max_attempts}"

        def add_hook(d: dict) -> bool:
            stop = d.setdefault("hooks", {}).setdefault("Stop", [])
            if any("provecheck hook" in h.get("command", "") for e in stop for h in e.get("hooks", [])):
                return False
            stop.append({"hooks": [{"type": "command", "command": command, "timeout": 900}]})
            return True

        path = root / ".claude" / "settings.json"
        print(("added Stop hook to " if _merge_json(path, add_hook) else "Stop hook already in ") + str(path))
    if not a.no_mcp:
        def add_mcp(d: dict) -> bool:
            servers = d.setdefault("mcpServers", {})
            if "provecheck" in servers:
                return False
            servers["provecheck"] = {"command": exe, "args": ["mcp"]}
            return True

        path = root / ".mcp.json"
        print(("added MCP server to " if _merge_json(path, add_mcp) else "MCP server already in ") + str(path))
    print("Restart Claude Code in this folder to pick these up.")
    return 0


def cmd_stats(a) -> int:
    print(history.stats())
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="provecheck", description="Make AI coding agents prove their claims.")
    p.add_argument("--version", action="version", version=f"provecheck {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", help="verify claims about the current change")
    c.add_argument("--repo", default=".", help="repository folder (default: .)")
    c.add_argument("--base", help="git ref to compare against (default: HEAD if uncommitted work, else HEAD~1)")
    src = c.add_mutually_exclusive_group()
    src.add_argument("-m", "--message", help="the agent's report, as text")
    src.add_argument("-f", "--report-file", help="file holding the agent's report ('-' for stdin)")
    c.add_argument("-t", "--transcript", help="Claude Code transcript (.jsonl), or 'latest'")
    c.add_argument("--claims", help="JSON file of structured claims")
    c.add_argument("--format", choices=["text", "json", "md"], default="text")
    c.add_argument("--receipt", help="also write an in-toto receipt to this file")
    c.add_argument("--sign", action="store_true", help="sign the receipt with cosign (keyless)")
    c.add_argument("-v", "--verbose", action="store_true", help="show skipped checks and claim sources")
    _add_check_options(c)
    c.set_defaults(fn=cmd_check)

    h = sub.add_parser("hook", help="Claude Code Stop hook (reads JSON on stdin)")
    h.add_argument("--max-attempts", type=int, default=3, help="blocks per prompt before handing to you (default 3)")
    _add_check_options(h)
    h.set_defaults(fn=cmd_hook, mutation_budget=120)
    # The hook blocks on refuted claims and on high-severity findings such as `assert True`,
    # as the README describes; a one-off `check` only fails on refuted claims unless asked.

    m = sub.add_parser("mcp", help="run the MCP server on stdio")
    m.set_defaults(fn=cmd_mcp)

    i = sub.add_parser("init", help="register the Stop hook and MCP server in this project")
    i.add_argument("--repo", default=".")
    i.add_argument("--max-attempts", type=int, default=3)
    i.add_argument("--no-hook", action="store_true")
    i.add_argument("--no-mcp", action="store_true")
    i.set_defaults(fn=cmd_init)

    s = sub.add_parser("stats", help="per-model over-claim stats from local history")
    s.set_defaults(fn=cmd_stats)
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
