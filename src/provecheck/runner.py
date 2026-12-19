"""Glue shared by the CLI, the Stop hook and the MCP server."""

from __future__ import annotations

import json
from pathlib import Path

from . import extract as rules
from .claims import Claim
from .context import Context, Options
from .repo import Repo
from .transcript import Session
from .verify import Report, verify

STATE_DIR = ".provecheck"
FILED_CLAIMS = "claims.json"


def filed_claims_path(root: Path) -> Path:
    return root / STATE_DIR / FILED_CLAIMS


def save_filed_claims(root: Path, claims: list[Claim]) -> Path:
    path = filed_claims_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    (path.parent / ".gitignore").write_text("*\n")
    path.write_text(json.dumps({"claims": [c.to_dict() for c in claims]}, indent=2))
    return path


def gather_claims(text: str, root: Path, claims_file: str | None = None,
                  use_llm: bool = False, use_filed: bool = True) -> tuple[list[Claim], list[str]]:
    """Claims from: a claims file, claims the agent filed over MCP, and the report text."""
    notes: list[str] = []
    claims: list[Claim] = []
    if claims_file:
        claims += rules.load_structured(claims_file)
    filed = filed_claims_path(root)
    if use_filed and filed.exists():
        got = rules.load_structured(filed)
        claims += got
        if got:
            notes.append(f"{len(got)} claim(s) filed by the agent via MCP")
    if text:
        if use_llm:
            from . import llm
            try:
                claims += llm.extract(text)
                notes.append("claims read from the report by Claude")
            except llm.LLMUnavailable as e:
                notes.append(f"Claude extraction unavailable ({e}); used the built-in rules")
                claims += rules.extract(text)
        else:
            claims += rules.extract(text)
    return claims, notes


def run_check(repo: Repo, claims: list[Claim], base: str | None = None,
              session: Session | None = None, options: Options | None = None, report: str = "") -> Report:
    with Context(repo, base or repo.default_base(), options or Options(), session, report=report) as ctx:
        return verify(ctx, claims)
