"""A small MCP server (stdio, JSON-RPC 2.0, no dependencies).

Gives the agent two tools:
  file_claims    state what it did as structured claims, so nothing
                 depends on parsing its prose. The Stop hook checks them.
  verify_claims  check claims now, before saying "done", and get the
                 evidence back.

Register with Claude Code:  provecheck init   (writes .mcp.json)
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import __version__
from . import report as fmt
from .claims import Claim, Kind
from .context import Options
from .repo import GitError, Repo
from .runner import gather_claims, run_check, save_filed_claims

PROTOCOL_VERSION = "2025-06-18"

_CLAIM_KINDS = [k.value for k in Kind if k not in (Kind.IMPORTS_RESOLVE, Kind.CALLS_MATCH_API)]

CLAIM_SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": _CLAIM_KINDS,
                 "description": "tests_pass | file_created | file_modified | file_deleted | only_changed | "
                                "symbol_exists | package_added | refactor_safe | command_ran"},
        "path": {"type": "string", "description": "file path, for file_* and symbol_exists"},
        "paths": {"type": "array", "items": {"type": "string"}, "description": "for only_changed"},
        "name": {"type": "string", "description": "symbol or package name"},
        "function": {"type": "string", "description": "for refactor_safe"},
        "command": {"type": "string", "description": "for command_ran"},
        "count": {"type": "integer", "description": "for tests_pass: number of tests"},
        "source": {"type": "string", "description": "your own sentence making this claim"},
    },
    "required": ["kind"],
}

TOOLS = [
    {
        "name": "file_claims",
        "description": ("Record what you did as structured claims before you finish. Each claim will be "
                        "checked against the repository (tests are re-run, files and symbols looked up, "
                        "packages checked on the registry). File only claims you believe are true."),
        "inputSchema": {"type": "object", "properties": {"claims": {"type": "array", "items": CLAIM_SCHEMA}},
                        "required": ["claims"]},
    },
    {
        "name": "verify_claims",
        "description": ("Check claims right now and get the evidence back: re-runs the tests on a clean copy, "
                        "checks test strength with mutation testing, checks new imports/APIs/packages, and scans "
                        "for weakened tests or config. Pass claims, or a draft of your final report, or both."),
        "inputSchema": {"type": "object", "properties": {
            "claims": {"type": "array", "items": CLAIM_SCHEMA},
            "report": {"type": "string", "description": "draft of your final message"},
            "mutation": {"type": "boolean", "description": "run mutation testing (slower); default true"},
        }},
    },
]


def _claims_from(args: dict) -> list[Claim]:
    out = []
    for d in args.get("claims") or []:
        try:
            kind = Kind(d["kind"])
        except (KeyError, ValueError):
            continue
        a = {k: d[k] for k in ("path", "paths", "name", "function", "command", "count") if k in d}
        out.append(Claim(kind, a, d.get("source", "")))
    return out


def _root() -> Path:
    return Path(os.environ.get("PROVECHECK_REPO") or os.getcwd())


def call_tool(name: str, args: dict) -> tuple[str, bool]:
    """Returns (text, is_error)."""
    try:
        repo = Repo(_root())
    except GitError as e:
        return str(e), True
    if name == "file_claims":
        claims = _claims_from(args)
        if not claims:
            return "No valid claims given. Each needs a `kind` from the allowed list.", True
        path = save_filed_claims(repo.root, claims)
        return f"Filed {len(claims)} claim(s) in {path}. They will be checked when you finish.", False
    if name == "verify_claims":
        claims = _claims_from(args)
        more, _ = gather_claims(args.get("report", ""), repo.root, use_filed=False)
        report = run_check(repo, claims + more, report=args.get("report", ""), options=Options(mutation=args.get("mutation", True),
                                                                mutation_budget=120))
        return fmt.markdown(report), False
    return f"unknown tool: {name}", True


def handle(msg: dict) -> dict | None:
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None  # a notification, e.g. notifications/initialized
    if method == "initialize":
        result = {"protocolVersion": msg.get("params", {}).get("protocolVersion", PROTOCOL_VERSION),
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "provecheck", "version": __version__}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        params = msg.get("params", {})
        try:
            text, is_error = call_tool(params.get("name", ""), params.get("arguments") or {})
        except Exception as e:
            text, is_error = f"provecheck error: {type(e).__name__}: {e}", True
        result = {"content": [{"type": "text", "text": text}], "isError": is_error}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def serve(stdin=None, stdout=None) -> None:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            reply = handle(msg) if isinstance(msg, dict) else None
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
