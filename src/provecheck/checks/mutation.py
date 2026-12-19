"""Are the tests strong enough to mean anything?

We make small bugs in the lines the agent changed (`<` to `<=`, `+` to
`-`, `True` to `False`, `return x` to `return None` ...) and run the
tests against each one. A test failing means the bug was caught
("killed"). If most bugs survive, "the tests pass" says little about the
change, so the claim is downgraded to WEAK and the surviving bugs are
listed.

Only lines in the diff are mutated, which keeps this fast enough to run
at the end of every agent turn. Python only, for now.
"""

from __future__ import annotations

import ast
import time
from dataclasses import dataclass

from ..claims import Claim, Evidence, Kind, Status
from ..context import Context
from ..repo import head_copy
from ..testrun import run_tests

NAME = "mutation"

_CMP_SWAP = {
    ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.LtE, ast.LtE: ast.Lt,
    ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Is: ast.IsNot, ast.IsNot: ast.Is,
    ast.In: ast.NotIn, ast.NotIn: ast.In,
}
_BIN_SWAP = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult,
             ast.FloorDiv: ast.Mult, ast.Mod: ast.FloorDiv}
_SYMBOLS = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=",
            ast.Is: "is", ast.IsNot: "is not", ast.In: "in", ast.NotIn: "not in", ast.Add: "+",
            ast.Sub: "-", ast.Mult: "*", ast.Div: "/", ast.FloorDiv: "//", ast.Mod: "%",
            ast.And: "and", ast.Or: "or"}


@dataclass
class Mutant:
    path: str
    line: int
    description: str
    source: str  # the whole mutated file


def _replace(source: str, node: ast.AST, new_text: str) -> str:
    """Replace the exact text span of `node`. AST offsets are UTF-8 bytes."""
    data = source.encode()
    starts = [0]
    for line in data.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    a = starts[node.lineno - 1] + node.col_offset
    b = starts[node.end_lineno - 1] + node.end_col_offset
    return (data[:a] + new_text.encode() + data[b:]).decode()


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body:
            first = n.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                ids.add(id(first.value))
    return ids


def _annotation_nodes(tree: ast.AST) -> set[int]:
    ids = set()
    for n in ast.walk(tree):
        anns = []
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            anns.append(n.returns)
            for a in n.args.args + n.args.kwonlyargs + n.args.posonlyargs:
                anns.append(a.annotation)
        elif isinstance(n, ast.AnnAssign):
            anns.append(n.annotation)
        for ann in anns:
            if ann is not None:
                ids.update(id(x) for x in ast.walk(ann))
    return ids


def mutants_for(path: str, source: str, lines: set[int]) -> list[Mutant]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    skip = _docstring_nodes(tree) | _annotation_nodes(tree)
    out: list[Mutant] = []

    def add(node: ast.AST, replacement: ast.AST | str, desc: str) -> None:
        text = replacement if isinstance(replacement, str) else ast.unparse(replacement)
        new = _replace(source, node, text)
        try:
            ast.parse(new)
        except SyntaxError:
            return
        if new != source:
            out.append(Mutant(path, node.lineno, desc, new))

    for node in ast.walk(tree):
        if id(node) in skip or getattr(node, "lineno", None) not in lines:
            continue
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _CMP_SWAP:
            new_op = _CMP_SWAP[type(node.ops[0])]
            m = ast.Compare(left=node.left, ops=[new_op()], comparators=node.comparators)
            add(node, m, f"`{_SYMBOLS[type(node.ops[0])]}` → `{_SYMBOLS[new_op]}`")
        elif isinstance(node, ast.BinOp) and type(node.op) in _BIN_SWAP:
            new_op = _BIN_SWAP[type(node.op)]
            add(node, ast.BinOp(left=node.left, op=new_op(), right=node.right),
                f"`{_SYMBOLS[type(node.op)]}` → `{_SYMBOLS[new_op]}`")
        elif isinstance(node, ast.BoolOp):
            new_op = ast.Or if isinstance(node.op, ast.And) else ast.And
            add(node, ast.BoolOp(op=new_op(), values=node.values),
                f"`{_SYMBOLS[type(node.op)]}` → `{_SYMBOLS[new_op]}`")
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            add(node, f"({ast.unparse(node.operand)})", "removed `not`")
        elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
            add(node, repr(not node.value), f"`{node.value}` → `{not node.value}`")
        elif isinstance(node, ast.Constant) and type(node.value) is int:
            add(node, repr(node.value + 1), f"`{node.value}` → `{node.value + 1}`")
        elif isinstance(node, ast.Return) and node.value is not None and not (
                isinstance(node.value, ast.Constant) and node.value.value is None):
            add(node, "return None", "`return …` → `return None`")
        elif isinstance(node, (ast.If, ast.While)):
            # negate only the condition, keep the body
            add(node.test, f"not ({ast.unparse(node.test)})", "condition negated")
        elif isinstance(node, ast.AugAssign) and type(node.op) in (ast.Add, ast.Sub):
            new_op = _BIN_SWAP[type(node.op)]
            add(node, ast.AugAssign(target=node.target, op=new_op(), value=node.value),
                f"`{_SYMBOLS[type(node.op)]}=` → `{_SYMBOLS[new_op]}=`")
    # One mutant per (line, description) is enough.
    seen, uniq = set(), []
    for m in out:
        key = (m.line, m.description)
        if key not in seen:
            seen.add(key)
            uniq.append(m)
    return uniq


def _spread(groups: list[list[Mutant]], limit: int) -> list[Mutant]:
    """Take mutants round-robin across files so one big file can't use the budget."""
    picked, i = [], 0
    while len(picked) < limit and any(i < len(g) for g in groups):
        for g in groups:
            if i < len(g) and len(picked) < limit:
                picked.append(g[i])
        i += 1
    return picked


def check(ctx: Context, claim: Claim) -> list[Evidence]:
    if claim.kind is not Kind.TESTS_PASS or not ctx.options.mutation:
        return []
    files = ctx.changed_source_files(".py")
    if not files:
        return [Evidence(NAME, Status.SKIPPED, "no changed Python source files to mutate")]
    if not ctx.test_command:
        return [Evidence(NAME, Status.SKIPPED, "no test command found")]
    baseline = ctx.head_test_run()
    if baseline is None or not baseline.ok or not baseline.ran_tests:
        return [Evidence(NAME, Status.SKIPPED, "tests do not pass cleanly, so mutation testing can't run")]

    groups = []
    for p in files:
        src = (ctx.repo.root / p).read_text(errors="replace")
        groups.append(mutants_for(p, src, ctx.repo.changed_lines(ctx.base, p)))
    mutants = _spread(groups, ctx.options.mutation_max)
    if not mutants:
        return [Evidence(NAME, Status.SKIPPED, "the changed lines have nothing to mutate")]

    per_mutant = max(10.0, baseline.seconds * 3 + 5)
    deadline = time.monotonic() + ctx.options.mutation_budget
    killed, survived, untested = 0, [], 0
    with head_copy(ctx.repo) as work:
        originals = {p: (work / p).read_text(errors="replace") for p in files}
        for m in mutants:
            if time.monotonic() > deadline:
                untested += 1
                continue
            (work / m.path).write_text(m.source)
            r = run_tests(ctx.test_command, work, per_mutant)
            (work / m.path).write_text(originals[m.path])
            if r.ok and r.ran_tests:
                survived.append(f"{m.path}:{m.line} {m.description}")
            else:
                killed += 1

    tried = killed + len(survived)
    if tried == 0:
        return [Evidence(NAME, Status.SKIPPED, "mutation time budget ran out before any mutant ran")]
    score = killed / tried
    data = {"killed": killed, "survived": survived, "tried": tried, "not_run": untested, "score": round(score, 2)}
    head = f"tests caught {killed} of {tried} small bugs planted in the changed lines ({score:.0%})"
    if score >= ctx.options.mutation_min_score:
        return [Evidence(NAME, Status.SUPPORTS, head, data)]
    shown = "; ".join(survived[:5])
    return [Evidence(NAME, Status.WEAK, f"{head}. Bugs the tests missed: {shown}", data)]
