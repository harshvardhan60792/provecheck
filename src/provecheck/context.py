"""Everything the checks need to know about one verification run.

Expensive things (copies of the code, the clean test run) are made once
and shared, so ten claims about tests cost one test run, not ten.
"""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path

from . import repo as gitrepo
from .repo import Repo
from .testrun import strip_test_paths, TestRun, detect_command, project_python, run_tests
from .transcript import Session

TEST_FILE_HINTS = ("test_", "_test.", ".test.", ".spec.", "/tests/", "/test/", "__tests__/", "conftest.py")


def is_test_file(path: str) -> bool:
    p = "/" + path.replace("\\", "/")
    name = p.rsplit("/", 1)[-1]
    return any(h in p or name.startswith(h) for h in TEST_FILE_HINTS)


@dataclass
class Options:
    test_command: str | None = None
    test_timeout: float = 900
    mutation: bool = True
    mutation_max: int = 25          # most mutants to run per check
    mutation_budget: float = 300    # seconds for all mutants together
    mutation_min_score: float = 0.6  # below this the tests are "weak"
    network: bool = True            # package registry lookups
    refactor_inputs: int = 200
    python: str | None = None       # interpreter for project code (default: the repo's .venv, else ours)
    full_suite: bool = True         # run the whole test suite for "no behaviour change" claims


@dataclass
class Context:
    repo: Repo
    base: str
    options: Options = field(default_factory=Options)
    session: Session | None = None
    report: str = ""                # the agent's report text, if any
    _stack: ExitStack = field(default_factory=ExitStack)
    _head: Path | None = None
    _base_dir: Path | None = None
    _changes: dict[str, str] | None = None
    _test_cmd: str | None = None
    _test_cmd_done: bool = False
    _head_run: TestRun | None = None

    # -- lifetime ----------------------------------------------------------
    def close(self) -> None:
        self._stack.close()

    def __enter__(self) -> "Context":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- shared, computed once -----------------------------------------------
    @property
    def changes(self) -> dict[str, str]:
        if self._changes is None:
            self._changes = self.repo.changes(self.base)
        return self._changes

    @property
    def head_dir(self) -> Path:
        if self._head is None:
            self._head = self._stack.enter_context(gitrepo.head_copy(self.repo))
        return self._head

    @property
    def base_dir(self) -> Path:
        if self._base_dir is None:
            self._base_dir = self._stack.enter_context(gitrepo.base_copy(self.repo, self.base))
        return self._base_dir

    def has_base(self) -> bool:
        return self.repo.has_ref(self.base)

    @property
    def test_command(self) -> str | None:
        if not self._test_cmd_done:
            self._test_cmd = self.options.test_command or detect_command(self.repo.root, self.python)
            self._test_cmd_done = True
        return self._test_cmd

    @property
    def python(self) -> str:
        return self.options.python or project_python(self.repo.root)

    @property
    def full_suite_command(self) -> str | None:
        """The command for the project's whole suite, if it differs from the one in use."""
        cmd = None
        if self.options.test_command:
            cmd = strip_test_paths(self.options.test_command, self.repo.root)
        cmd = cmd or detect_command(self.repo.root, self.python)
        return cmd if cmd and cmd != self.test_command else None

    def head_test_run(self) -> TestRun | None:
        """The test suite run once on a clean copy of the agent's work."""
        if self._head_run is None and self.test_command:
            self._head_run = run_tests(self.test_command, self.head_dir, self.options.test_timeout)
        return self._head_run

    # -- helpers -----------------------------------------------------------
    def changed_files(self, *statuses: str) -> list[str]:
        return sorted(p for p, s in self.changes.items() if not statuses or s in statuses)

    def changed_source_files(self, suffix: str = ".py") -> list[str]:
        return [p for p in self.changed_files("A", "M") if p.endswith(suffix) and not is_test_file(p)]
