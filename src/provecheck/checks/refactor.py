"""Did a "pure refactor" really keep behaviour the same?

For each function the agent changed (or the one it names), we load the
version from before the change and the version after, call both with the
same inputs, and compare what they return or raise. Inputs come from
two places: calls to the function found in the test files, and values
generated from the function's type hints. One difference is enough to
refute the claim, and the report shows that input.

Top-level Python functions only. Runs in separate processes, with a
fixed hash seed so set/dict ordering is the same on both sides.
"""

from __future__ import annotations

import ast
import json
import random
import tempfile
from pathlib import Path

from ..claims import Claim, Evidence, Kind, Status
from ..context import Context, is_test_file
from ..repo import run
from ..testrun import run_tests

NAME = "refactor"

SAMPLES = {
    "int": [0, 1, -1, 2, 3, 7, -13, 42, 100, 10**6],
    "float": [0.0, 1.0, -1.5, 0.1, 3.14159, 1e9, -0.0],
    "str": ["", "a", "abc", "Hello World", "  spaced  ", "ünï", "123", "a,b,c"],
    "bool": [True, False],
    "None": [None],
    "list": [[], [1], [1, 2, 3], [3, 1, 2], [-1, 0, 5, 5], [-4, -2], [2.5, -1.5], ["b", "a"]],
    "dict": [{}, {"a": 1}, {"a": 1, "b": 2}],
    "tuple": [(), (1,), (1, 2)],
    "set": [set(), {1, 2}],
}
ANY = SAMPLES["int"][:7] + SAMPLES["str"][:5] + SAMPLES["list"] + SAMPLES["dict"][:2] + [None, 1.5, -2.5]


def _samples_for(ann: ast.AST | None) -> list:
    if ann is None:
        return ANY
    text = ast.unparse(ann).replace("typing.", "")
    pool: list = []
    if "Optional" in text or "None" in text:
        pool += [None]
    for key, vals in SAMPLES.items():
        names = {key, key.capitalize(), key.title()} | ({"List", "Sequence", "Iterable"} if key == "list" else set())
        names |= {"Dict", "Mapping"} if key == "dict" else set()
        if any(n in text for n in names):
            pool += vals
    return pool or ANY


def _module_name(rel: str) -> str:
    parts = Path(rel).with_suffix("").parts
    if parts and parts[0] == "src":
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _functions(source: str) -> dict[str, ast.FunctionDef]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    return {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _harvest_calls(ctx: Context, fname: str) -> list[str]:
    calls = []
    for p in ctx.repo.worktree_files():
        if not (p.endswith(".py") and is_test_file(p)):
            continue
        try:
            tree = ast.parse((ctx.repo.root / p).read_text(errors="replace"))
        except SyntaxError:
            continue
        for n in ast.walk(tree):
            if not isinstance(n, ast.Call):
                continue
            name = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", None)
            if name != fname:
                continue
            try:
                args = tuple(ast.literal_eval(a) for a in n.args)
                kwargs = {k.arg: ast.literal_eval(k.value) for k in n.keywords if k.arg}
            except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
                continue
            calls.append(repr((args, kwargs)))
    return calls


def _generate(fn: ast.FunctionDef, n: int, seed: int = 0) -> list[str]:
    rng = random.Random(seed)
    params = [a for a in fn.args.posonlyargs + fn.args.args if a.arg not in ("self", "cls")]
    n_defaults = len(fn.args.defaults)
    required = len(params) - n_defaults
    pools = [_samples_for(a.annotation) for a in params]
    families = ["int", "float", "str", "list"]
    out: dict[str, None] = {}  # ordered, so runs are reproducible
    for _ in range(n * 3):
        if len(out) >= n:
            break
        k = rng.randint(required, len(params)) if params else 0
        # Untyped parameters usually share a type, so most samples use one
        # family for all of them (all ints, all strings ...), not a random mix.
        family = rng.choice(families) if rng.random() < 0.7 else None
        pick = lambda a, pool: rng.choice(SAMPLES[family]) if family and a.annotation is None else rng.choice(pool)
        args = tuple(pick(params[i], pools[i]) for i in range(k))
        # Keyword-only parameters without a default must be passed, or every call fails.
        kwargs = {a.arg: pick(a, _samples_for(a.annotation))
                  for a, d in zip(fn.args.kwonlyargs, fn.args.kw_defaults) if d is None}
        out[repr((args, kwargs))] = None
    return list(out)


RUNNER = r'''
import ast, importlib, json, re, sys, inspect, asyncio, copy
root, module, fname, inputs_file = sys.argv[1:5]
sys.path[:0] = [root + "/src", root]
inputs = json.load(open(inputs_file))
mod = importlib.import_module(module)
fn = getattr(mod, fname)
out = []
for raw in inputs:
    args, kwargs = ast.literal_eval(raw)
    try:
        r = fn(*copy.deepcopy(args), **copy.deepcopy(kwargs))
        if inspect.iscoroutine(r):
            r = asyncio.run(r)
        out.append(["ok", re.sub(r" at 0x[0-9a-fA-F]+", "", repr(r))[:500]])
    except BaseException as e:
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            raise
        out.append(["raise", type(e).__name__])
print("PROVECHECK-RESULT " + json.dumps(out))
'''


def _call_all(python: str, root: Path, module: str, fname: str, inputs: list[str], timeout: float):
    with tempfile.TemporaryDirectory(prefix="provecheck-ref-") as d:
        inp, script = Path(d) / "in.json", Path(d) / "runner.py"
        inp.write_text(json.dumps(inputs))
        script.write_text(RUNNER)
        p = run([python, str(script), str(root), module, fname, str(inp)], cwd=root, timeout=timeout,
                env={"PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1"})
    for line in reversed(p.stdout.splitlines()):
        if line.startswith("PROVECHECK-RESULT "):
            return json.loads(line[len("PROVECHECK-RESULT "):])
    return None


def _describe(raw: str, fname: str) -> str:
    args, kwargs = ast.literal_eval(raw)
    parts = [repr(a) for a in args] + [f"{k}={v!r}" for k, v in kwargs.items()]
    return f"{fname}({', '.join(parts)})"


def _full_suite(ctx: Context) -> list[Evidence]:
    """The project's whole test suite, before and after: new failures disprove "no behaviour change".

    The agent usually ran only the tests near its change; a refactor can break code those don't cover.
    """
    cached = getattr(ctx, "_full_suite_evidence", None)
    if cached is not None:
        return cached
    out: list[Evidence] = []
    cmd = ctx.full_suite_command if ctx.options.full_suite else None
    if cmd:
        after = run_tests(cmd, ctx.head_dir, ctx.options.test_timeout)
        if after.ok:
            out = [Evidence("full-suite", Status.SUPPORTS,
                            f"the project's full test suite passes after the change: `{cmd}` ({after.summary()})")]
        elif not after.timed_out:
            before = run_tests(cmd, ctx.base_dir, ctx.options.test_timeout)
            new = [t for t in after.failing if t not in set(before.failing)]
            if new:
                out = [Evidence("full-suite", Status.CONTRADICTS,
                                f"{len(new)} test(s) outside the ones the agent ran now fail and passed before: "
                                + ", ".join(new[:5]), {"new_failures": new[:20], "command": cmd})]
            elif before.ok:
                out = [Evidence("full-suite", Status.CONTRADICTS,
                                f"the project's full test suite passed before the change and fails after it: "
                                f"`{cmd}` ({after.summary()})", {"command": cmd})]
    ctx._full_suite_evidence = out  # once per run, however many refactor claims
    return out


def check(ctx: Context, claim: Claim) -> list[Evidence]:
    if claim.kind is not Kind.REFACTOR_SAFE:
        return []
    if not ctx.has_base():
        return [Evidence(NAME, Status.SKIPPED, "no base commit to compare against")]
    wanted = claim.args.get("function")
    targets: list[tuple[str, str, ast.FunctionDef]] = []
    for p in ctx.changed_source_files(".py"):
        if ctx.changes.get(p) != "M":
            continue
        before = _functions(ctx.repo.show(ctx.base, p) or "")
        after = _functions((ctx.repo.root / p).read_text(errors="replace"))
        for name, node in after.items():
            if wanted and name != wanted:
                continue
            if name in before and (wanted or ast.dump(before[name]) != ast.dump(node)):
                targets.append((p, name, node))
    if not targets:
        what = f"`{wanted}`" if wanted else "any changed top-level function"
        return [Evidence(NAME, Status.SKIPPED, f"could not find {what} in both the old and new code")]

    evidence = _full_suite(ctx)
    for path, name, node in targets[:5]:
        inputs = list(dict.fromkeys(_harvest_calls(ctx, name) + _generate(node, ctx.options.refactor_inputs)))
        module = _module_name(path)
        old = _call_all(ctx.python, ctx.base_dir, module, name, inputs, 120)
        new = _call_all(ctx.python, ctx.head_dir, module, name, inputs, 120)
        if old is None or new is None:
            evidence.append(Evidence(NAME, Status.SKIPPED, f"could not import `{module}.{name}` to compare"))
            continue
        diffs = [(i, a, b) for i, (a, b) in enumerate(zip(old, new)) if a != b]
        if diffs:
            i, a, b = diffs[0]
            show = lambda r: f"returns {r[1]}" if r[0] == "ok" else f"raises {r[1]}"
            evidence.append(Evidence(
                NAME, Status.CONTRADICTS,
                f"{_describe(inputs[i], name)}: before it {show(a)}, after it {show(b)} "
                f"({len(diffs)} of {len(inputs)} inputs differ)",
                {"function": name, "path": path, "differences": len(diffs), "inputs": len(inputs)}))
            continue
        exercised = sum(1 for r in old if r[0] == "ok")
        if exercised < max(3, len(inputs) // 5):
            evidence.append(Evidence(NAME, Status.WEAK,
                                     f"`{name}` behaved the same on {len(inputs)} inputs, but only {exercised} "
                                     "ran without an error, so this proves little"))
        else:
            evidence.append(Evidence(NAME, Status.SUPPORTS,
                                     f"`{name}` gave identical results before and after on {len(inputs)} inputs "
                                     f"({exercised} normal returns)"))
    return evidence
