"""Claims about files and symbols, checked against the real git diff."""

from __future__ import annotations

import ast
import re

from ..claims import Claim, Evidence, Kind, Status
from ..context import Context

NAME = "diff"


def _matches(claimed: str, actual: str) -> bool:
    claimed = claimed.strip("/").replace("\\", "/")
    return actual == claimed or actual.endswith("/" + claimed)


def _find(ctx: Context, claimed: str) -> list[str]:
    return [p for p in ctx.changes if _matches(claimed, p)]


def _exists(ctx: Context, claimed: str) -> list[str]:
    return [p for p in ctx.repo.worktree_files() if _matches(claimed, p)]


def check(ctx: Context, claim: Claim) -> list[Evidence]:
    k, a = claim.kind, claim.args

    if k in (Kind.FILE_CREATED, Kind.FILE_MODIFIED, Kind.FILE_DELETED):
        path = a.get("path", "")
        hits = _find(ctx, path)
        status = {p: ctx.changes[p] for p in hits}
        if k is Kind.FILE_CREATED:
            if any(s == "A" for s in status.values()):
                return [Evidence(NAME, Status.SUPPORTS, f"{path} is a new file in the diff")]
            if any(s == "M" for s in status.values()):
                return [Evidence(NAME, Status.CONTRADICTS, f"{path} already existed; it was modified, not created")]
            if _exists(ctx, path):
                return [Evidence(NAME, Status.CONTRADICTS, f"{path} exists but this change did not touch it")]
            return [Evidence(NAME, Status.CONTRADICTS, f"{path} does not exist")]
        if k is Kind.FILE_MODIFIED:
            if any(s in "AM" for s in status.values()):
                return [Evidence(NAME, Status.SUPPORTS, f"{path} is changed in the diff")]
            if _exists(ctx, path):
                return [Evidence(NAME, Status.CONTRADICTS, f"{path} exists but has no changes")]
            return [Evidence(NAME, Status.CONTRADICTS, f"{path} does not exist")]
        if any(s == "D" for s in status.values()):
            return [Evidence(NAME, Status.SUPPORTS, f"{path} is deleted in the diff")]
        if _exists(ctx, path):
            return [Evidence(NAME, Status.CONTRADICTS, f"{path} still exists")]
        return [Evidence(NAME, Status.CONTRADICTS, f"{path} was never part of the repository at the base")]

    if k is Kind.ONLY_CHANGED:
        claimed = a.get("paths", [])
        extra = [p for p in ctx.changes if not any(_matches(c, p) for c in claimed)]
        if extra:
            shown = ", ".join(extra[:8]) + (" …" if len(extra) > 8 else "")
            return [Evidence(NAME, Status.CONTRADICTS,
                             f"{len(extra)} other file(s) changed too: {shown}", {"extra": extra})]
        return [Evidence(NAME, Status.SUPPORTS, f"the diff touches only {', '.join(claimed)}")]

    if k is Kind.SYMBOL_EXISTS:
        return _symbol(ctx, a.get("name", ""), a.get("path"))

    return []


def _defines(source: str, name: str, path: str) -> list[int]:
    """Line numbers where `name` is defined as a function, method or class."""
    if path.endswith(".py"):
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return []
        return [n.lineno for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name]
    pattern = re.compile(
        rf"(?:\bfunction\s*\*?\s*{name}\b|\b(?:class|interface|struct|type|func|fn|def)\s+{name}\b"
        rf"|\b(?:const|let|var)\s+{name}\s*=|\bfunc\s+\([^)]*\)\s+{name}\b|^\s*(?:async\s+)?{name}\s*\([^)]*\)\s*\{{)",
        re.M)
    return [source.count("\n", 0, m.start()) + 1 for m in pattern.finditer(source)]


_CODE = (".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".kt", ".rb", ".php", ".cs", ".swift")


def _symbol(ctx: Context, name: str, path: str | None) -> list[Evidence]:
    if not name:
        return []
    changed = ctx.changed_files("A", "M")
    candidates = [p for p in changed if p.endswith(_CODE) and (not path or _matches(path, p))]
    for p in candidates:
        src = (ctx.repo.root / p).read_text(errors="replace")
        lines = _defines(src, name, p)
        if not lines:
            continue
        new = ctx.repo.changed_lines(ctx.base, p)
        if any(ln in new for ln in lines):
            return [Evidence(NAME, Status.SUPPORTS, f"{name} is defined at {p}:{lines[0]} in changed lines")]
        return [Evidence(NAME, Status.WEAK, f"{name} exists at {p}:{lines[0]} but that line was not changed")]
    for p in ctx.repo.worktree_files():
        if p.endswith(_CODE) and (not path or _matches(path, p)):
            try:
                src = (ctx.repo.root / p).read_text(errors="replace")
            except OSError:
                continue
            lines = _defines(src, name, p)
            if lines:
                return [Evidence(NAME, Status.WEAK, f"{name} exists at {p}:{lines[0]} but this change did not add it")]
    where = f" in {path}" if path else ""
    return [Evidence(NAME, Status.CONTRADICTS, f"no definition of {name}{where} found")]
