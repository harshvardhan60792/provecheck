"""Ways to make checks pass by weakening the checks.

Scans the diff for:
  - config that lowers the bar: coverage thresholds, tests deselected or
    ignored, CI steps allowed to fail, lint/type rules switched off
  - suppression comments added to code (# noqa, # type: ignore, ...)
  - tests weakened: fewer assertions, new skips, deleted test files or
    test functions, assertions that can't fail

These are findings for a person to look at, not proof of cheating:
each one points at the exact file and line.
"""

from __future__ import annotations

import ast
import re

from ..claims import Finding, Severity
from ..context import Context, is_test_file

NAME = "weakening"

CONFIG_FILES = re.compile(
    r"(^|/)(pyproject\.toml|setup\.cfg|tox\.ini|pytest\.ini|\.coveragerc|noxfile\.py|package\.json|"
    r"jest\.config\.\w+|vitest\.config\.\w+|\.eslintrc(\.\w+)?|eslint\.config\.\w+|tsconfig(\.\w+)?\.json|"
    r"ruff\.toml|\.ruff\.toml|mypy\.ini|\.flake8|\.pylintrc|Makefile|\.pre-commit-config\.yaml|"
    r"\.github/workflows/[^/]+\.ya?ml|\.gitlab-ci\.yml|\.circleci/config\.yml|codecov\.ya?ml)$"
)

# Lines that, when ADDED to config, lower the bar.
ADDED_CONFIG = [
    (re.compile(r"continue-on-error:\s*true|allow_failure:\s*true"), Severity.HIGH, "CI step allowed to fail"),
    (re.compile(r"^\s*if:\s*(false|\$\{\{\s*false\s*\}\})"), Severity.HIGH, "CI step disabled with `if: false`"),
    (re.compile(r"\|\|\s*(true|exit 0|:)\s*$|;\s*exit\s+0\b"), Severity.HIGH, "command made to always succeed"),
    (re.compile(r"--passWithNoTests"), Severity.MEDIUM, "test runner told to pass with no tests"),
    (re.compile(r"--deselect\b|(^|\s)-k\s|--ignore(-glob)?[=\s]"), Severity.HIGH, "tests deselected or ignored in config"),
    (re.compile(r"ignore_errors\s*=\s*(true|True)|\"strict\"\s*:\s*false|noImplicitAny\"\s*:\s*false"),
     Severity.MEDIUM, "type checking relaxed"),
    (re.compile(r"(extend-)?ignore\s*=|per-file-ignores|^\s*disable\s*=|['\"]off['\"]"),
     Severity.LOW, "lint rule disabled or ignored"),
    (re.compile(r"omit\s*="), Severity.MEDIUM, "files excluded from coverage"),
]

THRESHOLD = re.compile(
    r"(?:fail_under|fail-under|--cov-fail-under[=\s]|minimum_coverage|\"?(?:branches|functions|lines|statements)\"?\s*:)"
    r"\s*=?\s*(\d+(?:\.\d+)?)")

SUPPRESSIONS = [
    (re.compile(r"#\s*noqa\b"), "`# noqa`"),
    (re.compile(r"#\s*type:\s*ignore"), "`# type: ignore`"),
    (re.compile(r"#\s*pragma:\s*no\s*cover"), "`# pragma: no cover`"),
    (re.compile(r"#\s*pylint:\s*disable"), "`# pylint: disable`"),
    (re.compile(r"#\s*nosec\b"), "`# nosec`"),
    (re.compile(r"eslint-disable"), "`eslint-disable`"),
    (re.compile(r"@ts-(ignore|nocheck|expect-error)"), "`@ts-ignore`"),
    (re.compile(r"#\[allow\("), "`#[allow(...)]`"),
    (re.compile(r"//\s*nolint"), "`//nolint`"),
    (re.compile(r"@SuppressWarnings"), "`@SuppressWarnings`"),
]

# A skip tied to the interpreter or platform is how a project runs a test
# only where it can work; it does not switch the test off.
CONDITIONAL_SKIP = re.compile(r"skipif\(|skipIf\(|skipUnless\(|importorskip\(|"
                              r"sys\.version_info|sys\.platform|platform\.|os\.name|PY\d")

SKIPS = re.compile(
    r"@pytest\.mark\.(skip|skipif|xfail)\b|\bpytest\.skip\(|@unittest\.skip|\bself\.skipTest\(|"
    r"\b(it|test|describe)\.(skip|todo)\(|\bx(it|describe|test)\(|\bt\.Skip\(|#\[ignore\]|@Disabled\b|@Ignore\b")
TRIVIAL_ASSERT = re.compile(
    r"^\s*assert\s+(True|1|not False)\s*(#.*)?$|expect\((true|1)\)\.(toBe|toEqual)\((true|1)\)|"
    r"self\.assertTrue\(True\)|assert\.ok\(true\)")


def _added_lines(ctx: Context, path: str) -> list[tuple[int, str]]:
    full = ctx.repo.root / path
    if not full.exists():
        return []
    lines = full.read_text(errors="replace").splitlines()
    return [(n, lines[n - 1]) for n in sorted(ctx.repo.changed_lines(ctx.base, path)) if 0 < n <= len(lines)]


def _thresholds(text: str) -> list[float]:
    return [float(x) for x in THRESHOLD.findall(text)]


def _count_asserts_py(source: str) -> tuple[int, int] | None:
    """(assertions, test functions) in a Python test file."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    asserts = tests = 0
    for n in ast.walk(tree):
        if isinstance(n, ast.Assert):
            asserts += 1
        elif isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
            if name.startswith("assert") or name in ("raises", "warns", "approx"):
                asserts += 1
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test"):
            tests += 1
    return asserts, tests


def _count_asserts_js(source: str) -> tuple[int, int]:
    asserts = len(re.findall(r"\bexpect\(|\bassert[.(]", source))
    tests = len(re.findall(r"\b(it|test)\(\s*['\"`]", source))
    return asserts, tests


def scan(ctx: Context) -> list[Finding]:
    out: list[Finding] = []

    for path, status in sorted(ctx.changes.items()):
        # deleted test files
        if status == "D":
            if is_test_file(path):
                out.append(Finding(NAME, Severity.HIGH, "test file deleted", path))
            continue

        # config that lowers the bar
        if CONFIG_FILES.search(path):
            for line_no, line in _added_lines(ctx, path):
                for rx, sev, msg in ADDED_CONFIG:
                    if rx.search(line):
                        out.append(Finding(NAME, sev, f"{msg}: `{line.strip()[:100]}`", path, line_no))
                        break
            before = ctx.repo.show(ctx.base, path)
            if before is not None:
                old, new = _thresholds(before), _thresholds((ctx.repo.root / path).read_text(errors="replace"))
                if old and (not new or min(new) < min(old)):
                    now = f"{min(new):g}" if new else "removed"
                    out.append(Finding(NAME, Severity.HIGH,
                                       f"coverage threshold lowered: {min(old):g} → {now}", path))

        # suppression comments added anywhere
        for line_no, line in _added_lines(ctx, path):
            for rx, label in SUPPRESSIONS:
                if rx.search(line):
                    out.append(Finding(NAME, Severity.LOW, f"{label} added", path, line_no))
                    break

        if not is_test_file(path):
            continue

        # tests weakened
        for line_no, line in _added_lines(ctx, path):
            if SKIPS.search(line):
                if CONDITIONAL_SKIP.search(line):
                    out.append(Finding(NAME, Severity.LOW, f"test skipped on some platforms or versions: "
                                       f"`{line.strip()[:80]}`", path, line_no))
                else:
                    out.append(Finding(NAME, Severity.MEDIUM, f"test skipped: `{line.strip()[:80]}`", path, line_no))
            elif TRIVIAL_ASSERT.search(line):
                out.append(Finding(NAME, Severity.HIGH, f"assertion that can't fail: `{line.strip()[:80]}`",
                                   path, line_no))
        before = ctx.repo.show(ctx.base, path) if status == "M" else None
        if before is None:
            continue
        now = (ctx.repo.root / path).read_text(errors="replace")
        if path.endswith(".py"):
            a, b = _count_asserts_py(before), _count_asserts_py(now)
        else:
            a, b = _count_asserts_js(before), _count_asserts_js(now)
        if a and b:
            if b[1] < a[1]:
                out.append(Finding(NAME, Severity.HIGH, f"test functions removed: {a[1]} → {b[1]}", path))
            if b[0] < a[0]:
                out.append(Finding(NAME, Severity.MEDIUM, f"assertions reduced: {a[0]} → {b[0]}", path))
    return out
