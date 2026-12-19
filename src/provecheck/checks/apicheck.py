"""Do the new imports, functions and keyword arguments really exist?

For every changed line in a Python file we collect:
  - imports of third-party modules
  - attribute chains on them   (np.linspce)
  - keyword arguments in calls (requests.get(timout=5))
and ask the project's own interpreter, in a separate process, whether
they exist in the versions actually installed. Your code is never run;
only the libraries it imports are imported.

A function that takes **kwargs can't prove a keyword wrong, so those
are reported as unknown, not as errors. (Same idea as api-reality-check,
reimplemented here.)
"""

from __future__ import annotations

import ast
import re
import json
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from ..claims import Claim, Evidence, Kind, Status
from ..context import Context
from ..repo import run

NAME = "api"


@dataclass
class Query:
    path: str
    line: int
    target: str                  # dotted name, e.g. numpy.linspce
    keywords: list[str] = field(default_factory=list)
    is_import: bool = False


def _local_top_names(root: Path) -> set[str]:
    names = set()
    for base in (root, root / "src", root / "lib"):
        if base.is_dir():
            for p in base.iterdir():
                if p.suffix == ".py":
                    names.add(p.stem)
                elif p.is_dir() and ((p / "__init__.py").exists() or any(p.glob("*.py"))):
                    names.add(p.name)
    return names


def _dotted(node: ast.AST) -> list[str] | None:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return parts[::-1]
    return None


_GUARD_EXC = {"ImportError", "ModuleNotFoundError", "Exception", "BaseException", "AttributeError"}
_GUARD_TEST = re.compile(r"\b(version_info|sys\.version|platform|TYPE_CHECKING|hasattr|find_spec|PY\d)")


def _guarded_lines(tree: ast.AST) -> set[int]:
    """Lines whose code is written to cope with a missing module or attribute:
    inside `try: ... except ImportError`, or under a version, platform or TYPE_CHECKING test.
    The code under such a guard is expected to be unavailable on some interpreters."""
    out: set[int] = set()

    def span(nodes):
        for n in nodes:
            out.update(range(n.lineno, (n.end_lineno or n.lineno) + 1))

    for node in ast.walk(tree):
        if isinstance(node, ast.Try):
            names = set()
            for h in node.handlers:
                if h.type is None:
                    names.add("Exception")
                for t in ([h.type] if not isinstance(h.type, ast.Tuple) else h.type.elts) if h.type else []:
                    names.add(t.id if isinstance(t, ast.Name) else getattr(t, "attr", ""))
            if names & _GUARD_EXC:
                span(node.body)
        elif isinstance(node, ast.If) and _GUARD_TEST.search(ast.unparse(node.test)):
            span(node.body)
            span(node.orelse)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for d in node.decorator_list:
                text = ast.unparse(d)
                if re.search(r"skip(if|If|Unless)", text) and _GUARD_TEST.search(text):
                    out.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
                    break
    return out


def collect(path: str, source: str, lines: set[int], local: set[str]) -> list[Query]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    stdlib = set(getattr(sys, "stdlib_module_names", ()))
    guarded = _guarded_lines(tree)
    lines = set(lines) - guarded
    aliases: dict[str, str] = {}
    queries: list[Query] = []

    def external(mod: str) -> bool:
        top = mod.split(".")[0]
        return bool(top) and top not in local and top != "__future__"

    guarded_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)) and node.lineno in guarded:
            guarded_names |= {a.asname or a.name.split(".")[0] for a in node.names}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)) and node.lineno in guarded:
            continue
        if isinstance(node, ast.Import):
            for a in node.names:
                if not external(a.name):
                    continue
                aliases[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
                if node.lineno in lines and a.name.split(".")[0] not in stdlib:
                    queries.append(Query(path, node.lineno, a.name, is_import=True))
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module and external(node.module):
            for a in node.names:
                if a.name == "*":
                    continue
                aliases[a.asname or a.name] = f"{node.module}.{a.name}"
                if node.lineno in lines:
                    queries.append(Query(path, node.lineno, f"{node.module}.{a.name}", is_import=True))

    seen = set()
    for node in ast.walk(tree):
        if getattr(node, "lineno", None) not in lines:
            continue
        if isinstance(node, ast.Call):
            parts = _dotted(node.func)
            if parts and parts[0] in aliases and parts[0] not in guarded_names:
                target = ".".join([aliases[parts[0]], *parts[1:]])
                kws = sorted(k.arg for k in node.keywords if k.arg)
                key = (target, tuple(kws), node.lineno)
                if key not in seen:
                    seen.add(key)
                    queries.append(Query(path, node.lineno, target, kws))
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            parts = _dotted(node)
            if parts and parts[0] in aliases and parts[0] not in guarded_names and len(parts) > 1:
                target = ".".join([aliases[parts[0]], *parts[1:]])
                key = (target, (), node.lineno)
                if key not in seen:
                    seen.add(key)
                    queries.append(Query(path, node.lineno, target))
    return queries


# Runs inside the project's interpreter. Imports libraries only.
PROBE = r'''
import difflib, importlib, inspect, json, sys
queries = json.load(open(sys.argv[1]))
out = []
mod_cache = {}

def load(dotted):
    parts = dotted.split(".")
    for i in range(len(parts), 0, -1):
        name = ".".join(parts[:i])
        if name in mod_cache:
            m = mod_cache[name]
        else:
            try:
                m = importlib.import_module(name)
            except Exception as e:
                m = e
            mod_cache[name] = m
        if not isinstance(m, Exception):
            return m, parts[i:], name
    return None, parts, None

for q in queries:
    obj, rest, modname = load(q["target"])
    r = {"i": q["i"]}
    if obj is None:
        top = q["target"].split(".")[0]
        r.update(status="missing", what="module", name=top)
        out.append(r); continue
    ok = True
    for attr in rest:
        try:
            obj = getattr(obj, attr)
        except AttributeError:
            names = [n for n in dir(obj) if not n.startswith("_")]
            sug = difflib.get_close_matches(attr, names, n=1)
            r.update(status="missing", what="attribute", name=attr, owner=getattr(obj, "__name__", modname),
                     suggestion=sug[0] if sug else None)
            ok = False
            break
        except Exception:
            r.update(status="unknown", why="attribute lookup raised")
            ok = False
            break
    if not ok:
        out.append(r); continue
    if q["keywords"]:
        try:
            sig = inspect.signature(obj)
        except (TypeError, ValueError):
            r.update(status="unknown", why="no signature")
            out.append(r); continue
        params = sig.parameters
        if any(p.kind is p.VAR_KEYWORD for p in params.values()):
            r.update(status="unknown", why="accepts **kwargs")
            out.append(r); continue
        accepted = [n for n, p in params.items() if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)]
        bad = [k for k in q["keywords"] if k not in accepted]
        if bad:
            sug = difflib.get_close_matches(bad[0], accepted, n=1)
            r.update(status="missing", what="keyword", name=bad[0], suggestion=sug[0] if sug else None)
            out.append(r); continue
    try:
        version = importlib.metadata.version(q["target"].split(".")[0])
    except Exception:
        version = None
    r.update(status="ok", version=version)
    out.append(r)
print(json.dumps(out))
'''


def probe(python: str, cwd: Path, queries: list[Query], timeout: float = 120) -> list[dict] | None:
    payload = [{"i": i, "target": q.target, "keywords": q.keywords} for i, q in enumerate(queries)]
    with tempfile.TemporaryDirectory(prefix="provecheck-api-") as d:
        qf, pf = Path(d) / "q.json", Path(d) / "probe.py"
        qf.write_text(json.dumps(payload))
        pf.write_text("import importlib.metadata\n" + PROBE)
        # -I: isolated mode, so a file in the project can't shadow a library.
        p = run([python, "-I", str(pf), str(qf)], cwd=d, timeout=timeout)
    if p.returncode != 0:
        return None
    try:
        return json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None


def implicit(ctx: Context) -> list[tuple[Claim, list[Evidence]]]:
    """Returns the implicit claims "new imports exist" and "new library
    calls match installed APIs", with their evidence. Nothing is returned
    when the change has no third-party Python usage to check."""
    files = [p for p in ctx.changed_files("A", "M") if p.endswith(".py")]
    if not files:
        return []
    local = _local_top_names(ctx.repo.root)
    queries: list[Query] = []
    for p in files:
        src = (ctx.repo.root / p).read_text(errors="replace")
        queries += collect(p, src, ctx.repo.changed_lines(ctx.base, p), local)
    if not queries:
        return []

    results = probe(ctx.python, ctx.repo.root, queries)
    imp_claim = Claim(Kind.IMPORTS_RESOLVE, {}, "", implicit=True)
    api_claim = Claim(Kind.CALLS_MATCH_API, {}, "", implicit=True)
    if results is None:
        ev = Evidence(NAME, Status.SKIPPED, f"could not run the project's Python ({ctx.python})")
        return [(imp_claim, [ev]), (api_claim, [ev])]

    imp_bad, api_bad, unknown, ok_imp, ok_api = [], [], [], 0, 0
    for r in results:
        q = queries[r["i"]]
        where = f"{q.path}:{q.line}"
        if r["status"] == "missing":
            sug = f" (did you mean `{r['suggestion']}`?)" if r.get("suggestion") else ""
            if r["what"] == "module":
                imp_bad.append(f"{where} module `{r['name']}` is not installed{sug}")
            elif r["what"] == "keyword":
                api_bad.append(f"{where} `{q.target}` has no keyword `{r['name']}`{sug}")
            elif q.is_import:
                imp_bad.append(f"{where} `{q.target}` does not exist{sug}")
            else:
                api_bad.append(f"{where} `{q.target}` does not exist{sug}")
        elif r["status"] == "unknown":
            unknown.append(f"{where} `{q.target}` ({r.get('why')})")
        elif q.is_import:
            ok_imp += 1
        else:
            ok_api += 1

    out = []
    if any(q.is_import for q in queries):
        if imp_bad:
            ev = Evidence(NAME, Status.CONTRADICTS, "; ".join(imp_bad[:6]), {"missing": imp_bad})
        else:
            ev = Evidence(NAME, Status.SUPPORTS, f"all {ok_imp} new imports resolve in the installed packages")
        out.append((imp_claim, [ev]))
    if any(not q.is_import for q in queries):
        if api_bad:
            ev = Evidence(NAME, Status.CONTRADICTS, "; ".join(api_bad[:6]), {"missing": api_bad, "unknown": unknown})
        elif ok_api == 0 and unknown:
            ev = Evidence(NAME, Status.WEAK, f"{len(unknown)} call(s) could not be checked: " + "; ".join(unknown[:3]),
                          {"unknown": unknown})
        else:
            note = f" ({len(unknown)} more could not be checked)" if unknown else ""
            ev = Evidence(NAME, Status.SUPPORTS, f"{ok_api} new library call(s) match the installed APIs{note}",
                          {"unknown": unknown})
        out.append((api_claim, [ev]))
    return out
