"""Find a project's test command, run it, and read the result.

The exit code is the main signal. The output is parsed for counts so
that "0 tests ran, exit 0" is not mistaken for a pass.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .repo import Proc, run


@dataclass
class Counts:
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    found: bool = False  # True when a known summary line was seen

    @property
    def total(self) -> int:
        return self.passed + self.failed + self.errors

    def to_dict(self) -> dict:
        return {"passed": self.passed, "failed": self.failed, "errors": self.errors,
                "skipped": self.skipped, "parsed": self.found}


@dataclass
class TestRun:
    command: str
    returncode: int
    counts: Counts
    seconds: float
    timed_out: bool = False
    tail: str = ""
    failing: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return (self.returncode == 0 and not self.timed_out
                and self.counts.failed == 0 and self.counts.errors == 0)

    @property
    def ran_tests(self) -> bool:
        # A pass needs at least one test that ran. Unknown runners whose
        # output we can't parse get the benefit of the exit code only.
        return self.counts.total > 0 or not self.counts.found

    def summary(self) -> str:
        c = self.counts
        if self.timed_out:
            return f"`{self.command}` timed out after {self.seconds:.0f}s"
        if c.found:
            parts = [f"{c.passed} passed"]
            if c.failed:
                parts.append(f"{c.failed} failed")
            if c.errors:
                parts.append(f"{c.errors} errors")
            if c.skipped:
                parts.append(f"{c.skipped} skipped")
            counts = ", ".join(parts)
        else:
            counts = "counts not parsed"
        return f"`{self.command}` exit {self.returncode} ({counts})"

    def to_dict(self) -> dict:
        return {"command": self.command, "returncode": self.returncode,
                "counts": self.counts.to_dict(), "seconds": round(self.seconds, 2),
                "timed_out": self.timed_out, "failing": self.failing[:20]}


def project_python(root: Path) -> str:
    for name in (".venv", "venv"):
        for rel in ("bin/python", "Scripts/python.exe"):
            cand = root / name / rel
            if cand.exists():
                return str(cand)
    return sys.executable


def _has_python_tests(root: Path) -> bool:
    for pattern in ("test_*.py", "*_test.py"):
        for p in root.rglob(pattern):
            if not any(part in {".venv", "venv", "node_modules", ".git"} for part in p.parts):
                return True
    return False


def strip_test_paths(command: str, root: Path) -> str | None:
    """The same command without the test files or node ids at its end, so it runs
    the whole suite with the same interpreter, flags and environment.
    None if the command names no test paths."""
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    n = len(words)
    while n > 1 and ("::" in words[n - 1] or (root / words[n - 1].split("::")[0]).exists()):
        n -= 1
    if n == len(words):
        return None
    return " ".join(shlex.quote(w) if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", w) or " " in w else w
                    for w in words[:n])


def detect_command(root: Path, python: str | None = None) -> str | None:
    """Best guess at the command that runs this project's tests."""
    pkg = root / "package.json"
    if pkg.exists():
        try:
            script = json.loads(pkg.read_text()).get("scripts", {}).get("test", "")
        except (ValueError, OSError):
            script = ""
        if script and "no test specified" not in script:
            return "npm test --silent"
    if (root / "go.mod").exists():
        return "go test -v ./..."
    if (root / "Cargo.toml").exists():
        return "cargo test"
    if _has_python_tests(root) or (root / "pytest.ini").exists():
        py = python or project_python(root)
        has_pytest = run([py, "-c", "import pytest"], cwd=root, timeout=60).returncode == 0
        q = shlex.quote(py)
        if has_pytest:
            return f"{q} -m pytest -q -p no:cacheprovider"
        return f"{q} -m unittest discover -v"
    return None


_PYTEST_WORD = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)")


def parse_counts(output: str) -> Counts:
    c = Counts()
    lines = output.splitlines()

    # pytest: the last line that looks like "3 passed, 1 failed in 0.1s"
    for line in reversed(lines):
        if re.search(r"\b(passed|failed|error|errors|no tests ran)\b", line) and re.search(r"\bin [\d.]+s\b", line):
            for n, word in _PYTEST_WORD.findall(line):
                n = int(n)
                if word == "passed" or word == "xpassed":
                    c.passed += n
                elif word == "failed":
                    c.failed += n
                elif word.startswith("error"):
                    c.errors += n
                else:
                    c.skipped += n
            c.found = True
            return c

    # unittest: "Ran 5 tests in 0.01s" then "OK" / "FAILED (failures=1, errors=2)"
    m = re.search(r"^Ran (\d+) tests? in", output, re.M)
    if m:
        ran = int(m.group(1))
        fails = re.search(r"failures=(\d+)", output)
        errs = re.search(r"errors=(\d+)", output)
        skips = re.search(r"skipped=(\d+)", output)
        c.failed = int(fails.group(1)) if fails else 0
        c.errors = int(errs.group(1)) if errs else 0
        c.skipped = int(skips.group(1)) if skips else 0
        c.passed = max(ran - c.failed - c.errors - c.skipped, 0)
        c.found = True
        return c

    # jest: "Tests:       1 failed, 3 passed, 4 total"
    # vitest: "Tests  1 failed | 2 passed (3)"
    m = (re.search(r"^Tests:\s+(.*\d+ total)", output, re.M)
         or re.search(r"^\s*Tests\s+(.*)\(\d+\)\s*$", output, re.M))
    if m:
        for n, word in re.findall(r"(\d+) (passed|failed|skipped|todo)", m.group(1)):
            if word == "passed":
                c.passed += int(n)
            elif word == "failed":
                c.failed += int(n)
            else:
                c.skipped += int(n)
        c.found = True
        return c

    # cargo: "test result: ok. 3 passed; 0 failed; 1 ignored"
    results = re.findall(r"test result: \w+\. (\d+) passed; (\d+) failed; (\d+) ignored", output)
    if results:
        for p, f, i in results:
            c.passed += int(p)
            c.failed += int(f)
            c.skipped += int(i)
        c.found = True
        return c

    # go test -v: "--- PASS: TestX" / "--- FAIL: TestX"
    go_pass = len(re.findall(r"^\s*--- PASS:", output, re.M))
    go_fail = len(re.findall(r"^\s*--- FAIL:", output, re.M))
    go_skip = len(re.findall(r"^\s*--- SKIP:", output, re.M))
    if go_pass or go_fail or re.search(r"^(ok|FAIL)\s+\S+", output, re.M):
        c.passed, c.failed, c.skipped, c.found = go_pass, go_fail, go_skip, True
        return c

    return c


def failing_tests(output: str) -> list[str]:
    names: list[str] = []
    names += re.findall(r"^FAILED (\S+)", output, re.M)                  # pytest
    names += re.findall(r"^(?:FAIL|ERROR): (\S+ \([^)]+\))", output, re.M)  # unittest
    names += re.findall(r"^\s*--- FAIL: (\S+)", output, re.M)             # go
    names += re.findall(r"^\s*✕ (.+?)(?: \(\d+ ?ms\))?$", output, re.M)   # jest
    return list(dict.fromkeys(names))


def run_tests(command: str, cwd: Path, timeout: float = 900) -> TestRun:
    p: Proc = run(command, cwd=cwd, timeout=timeout,
                  env={"PYTHONDONTWRITEBYTECODE": "1", "CI": "1"})
    out = p.output
    return TestRun(
        command=command,
        returncode=p.returncode,
        counts=parse_counts(out),
        seconds=p.seconds,
        timed_out=p.timed_out,
        tail="\n".join(out.strip().splitlines()[-30:]),
        failing=failing_tests(out),
    )
