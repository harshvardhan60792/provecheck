import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from provecheck.context import Context, Options  # noqa: E402
from provecheck.repo import Repo  # noqa: E402


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   cwd=cwd, check=True, capture_output=True)


class Fixture:
    """A throwaway git repo: commit `base` files, then write `change` files
    (None deletes a file) without committing, like an agent mid-task."""

    def __init__(self, path: Path):
        self.path = path

    def write(self, files: dict):
        for rel, text in files.items():
            p = self.path / rel
            if text is None:
                p.unlink()
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)

    def commit(self, files: dict, msg="base"):
        self.write(files)
        git(self.path, "add", "-A")
        git(self.path, "commit", "-qm", msg)

    def context(self, **opts) -> Context:
        opts.setdefault("network", False)
        repo = Repo(self.path)
        return Context(repo, repo.default_base(), Options(**opts))


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("PROVECHECK_HOME", str(tmp_path / "home"))
    d = tmp_path / "repo"
    d.mkdir()
    git(d, "init", "-q", "-b", "main")
    return Fixture(d)


CALC = '''def add(a, b):
    return a + b


def clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x
'''

CALC_TESTS = '''from calc import add, clamp


def test_add():
    assert add(2, 3) == 5
    assert add(-1, 1) == 0


def test_clamp():
    assert clamp(5, 0, 10) == 5
    assert clamp(-5, 0, 10) == 0
    assert clamp(50, 0, 10) == 10
    assert clamp(0, 0, 10) == 0
    assert clamp(10, 0, 10) == 10
'''
