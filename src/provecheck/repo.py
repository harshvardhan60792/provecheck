"""Git and process helpers.

Everything that touches git goes through here, so the rest of the code
can ask simple questions: what changed since the base, which lines
changed, what did a file look like before.
"""

from __future__ import annotations

import io
import os
import signal
import shutil
import subprocess
import tarfile
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

# Folders we link into clean copies instead of copying: they hold installed
# dependencies, which git ignores, but tests need.
DEPENDENCY_DIRS = (".venv", "venv", "node_modules")


@dataclass
class Proc:
    returncode: int
    stdout: str
    stderr: str
    seconds: float
    timed_out: bool = False

    @property
    def output(self) -> str:
        return self.stdout + ("\n" + self.stderr if self.stderr else "")


def run(cmd: list[str] | str, cwd: str | Path, timeout: float = 600, env: dict | None = None) -> Proc:
    """Run a command and never raise: failures come back in Proc."""
    start = time.monotonic()
    full_env = {**os.environ, **(env or {})}
    # Own process group, so a timeout kills the test runner and everything it
    # started, not just the shell (which would leave us waiting on the pipes).
    try:
        p = subprocess.Popen(cmd, cwd=str(cwd), shell=isinstance(cmd, str), stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True,
                             errors="replace", env=full_env, start_new_session=True)
    except OSError as e:
        return Proc(-1, "", str(e), time.monotonic() - start)
    try:
        out, err = p.communicate(timeout=timeout)
        return Proc(p.returncode, out, err, time.monotonic() - start)
    except subprocess.TimeoutExpired:
        _kill_group(p)
        out, err = p.communicate()
        return Proc(-1, out or "", err or "", time.monotonic() - start, timed_out=True)


def _kill_group(p: subprocess.Popen) -> None:
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        p.kill()


class GitError(RuntimeError):
    pass


class Repo:
    def __init__(self, path: str | Path):
        p = run(["git", "rev-parse", "--show-toplevel"], cwd=path, timeout=30)
        if p.returncode != 0:
            raise GitError(f"not a git repository: {path}")
        self.root = Path(p.stdout.strip())

    # -- low level -------------------------------------------------------
    def git(self, *args: str, timeout: float = 60) -> Proc:
        return run(["git", "--no-pager", *args], cwd=self.root, timeout=timeout)

    def ok(self, *args: str) -> str:
        p = self.git(*args)
        if p.returncode != 0:
            raise GitError(f"git {' '.join(args)} failed: {p.stderr.strip()}")
        return p.stdout

    # -- questions ---------------------------------------------------------
    def has_ref(self, ref: str) -> bool:
        return self.git("rev-parse", "--verify", "--quiet", ref + "^{commit}").returncode == 0

    def is_dirty(self) -> bool:
        return bool(self.ok("status", "--porcelain", "--untracked-files=normal").strip())

    def default_base(self) -> str:
        """Uncommitted work is checked against HEAD; a clean tree against
        the commit before HEAD (the agent's last commit)."""
        if self.is_dirty() or not self.has_ref("HEAD~1"):
            return "HEAD"
        return "HEAD~1"

    def head_sha(self) -> str:
        return self.ok("rev-parse", "HEAD").strip() if self.has_ref("HEAD") else ""

    def changes(self, base: str) -> dict[str, str]:
        """path -> 'A' added, 'M' modified, 'D' deleted (working tree vs base)."""
        out: dict[str, str] = {}
        if self.has_ref(base):
            for line in self.ok("diff", "--name-status", "--no-renames", base).splitlines():
                parts = line.split("\t")
                if len(parts) >= 2:
                    out[parts[-1]] = parts[0][0]
        for path in self.ok("ls-files", "--others", "--exclude-standard").splitlines():
            if path:
                out[path] = "A"
        return out

    def changed_lines(self, base: str, path: str) -> set[int]:
        """Line numbers (in the new file) that were added or changed."""
        full = self.root / path
        if not full.exists():
            return set()
        tracked_at_base = self.has_ref(base) and self.show(base, path) is not None
        if not tracked_at_base:
            with open(full, errors="replace") as f:
                return set(range(1, sum(1 for _ in f) + 1))
        lines: set[int] = set()
        for row in self.ok("diff", "-U0", base, "--", path).splitlines():
            if row.startswith("@@"):
                # @@ -a,b +c,d @@
                plus = row.split("+", 1)[1].split(" ", 1)[0]
                start, _, count = plus.partition(",")
                n = int(count) if count else 1
                lines.update(range(int(start), int(start) + n))
        return lines

    def show(self, ref: str, path: str) -> str | None:
        p = self.git("show", f"{ref}:{path}")
        return p.stdout if p.returncode == 0 else None

    def worktree_files(self) -> list[str]:
        files = self.ok("ls-files", "--cached", "--others", "--exclude-standard").splitlines()
        return sorted({f for f in files if f and (self.root / f).is_file()})


# -- clean copies ------------------------------------------------------------

def _link_dependencies(src_root: Path, dst_root: Path) -> None:
    for name in DEPENDENCY_DIRS:
        src = src_root / name
        if src.is_dir() and not (dst_root / name).exists():
            os.symlink(src, dst_root / name, target_is_directory=True)


@contextmanager
def head_copy(repo: Repo) -> Iterator[Path]:
    """A throwaway copy of the working tree as the agent left it:
    tracked and untracked files, nothing git ignores (no caches, no stray
    build output), dependency folders linked."""
    tmp = Path(tempfile.mkdtemp(prefix="provecheck-head-"))
    try:
        for rel in repo.worktree_files():
            dst = tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            src = repo.root / rel
            if src.is_symlink():
                os.symlink(os.readlink(src), dst)
            else:
                shutil.copy2(src, dst)
        _link_dependencies(repo.root, tmp)
        yield tmp
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@contextmanager
def base_copy(repo: Repo, base: str) -> Iterator[Path]:
    """A throwaway copy of the code at the base commit."""
    tmp = Path(tempfile.mkdtemp(prefix="provecheck-base-"))
    try:
        p = subprocess.run(
            ["git", "archive", "--format=tar", base],
            cwd=repo.root, capture_output=True, timeout=300,
        )
        if p.returncode != 0:
            raise GitError(f"git archive {base} failed: {p.stderr.decode(errors='replace')}")
        with tarfile.open(fileobj=io.BytesIO(p.stdout)) as tar:
            try:
                tar.extractall(tmp, filter="data")
            except TypeError:  # Python without extraction filters
                tar.extractall(tmp)
        _link_dependencies(repo.root, tmp)
        yield tmp
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
