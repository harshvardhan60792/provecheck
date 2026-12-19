"""A receipt: the report as an in-toto Statement (v1), optionally signed.

The statement binds the verdicts to exactly what was checked: the HEAD
commit, plus a SHA-256 of the uncommitted diff when there is one. With
`--sign`, it is signed with Sigstore's `cosign sign-blob` if cosign is
installed; without signing a receipt is tamper-evident (hashes), not
tamper-proof.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .repo import Repo, run
from .verify import Report

STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
PREDICATE_TYPE = "urn:provecheck:receipt:v1"


def worktree_digest(repo: Repo, base: str) -> str:
    h = hashlib.sha256()
    h.update(repo.git("diff", "--binary", base).stdout.encode())
    for p in sorted(repo.ok("ls-files", "--others", "--exclude-standard").splitlines()):
        h.update(p.encode() + b"\0")
        try:
            h.update((repo.root / p).read_bytes())
        except OSError:
            pass
    return h.hexdigest()


def statement(report: Report, repo: Repo) -> dict:
    subjects = []
    if report.head:
        subjects.append({"name": f"git:{repo.root.name}", "digest": {"gitCommit": report.head}})
    if repo.is_dirty():
        subjects.append({"name": f"worktree-diff:{report.base}", "digest": {"sha256": worktree_digest(repo, report.base)}})
    return {
        "_type": STATEMENT_TYPE,
        "subject": subjects,
        "predicateType": PREDICATE_TYPE,
        "predicate": {
            "verifier": {"name": "provecheck", "version": __version__},
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "passed": not report.failed(),
            **report.to_dict(),
        },
    }


def write(report: Report, repo: Repo, out: Path, sign: bool = False) -> list[str]:
    """Write the statement; returns human-readable notes about what was done."""
    out.write_text(json.dumps(statement(report, repo), indent=2, default=str))
    notes = [f"receipt written to {out}"]
    if sign:
        cosign = shutil.which("cosign")
        if not cosign:
            notes.append("not signed: cosign is not installed (https://docs.sigstore.dev)")
        else:
            bundle = out.with_suffix(out.suffix + ".sigstore.json")
            p = run([cosign, "sign-blob", "--yes", "--bundle", str(bundle), str(out)], cwd=out.parent, timeout=300)
            notes.append(f"signed: {bundle}" if p.returncode == 0 else f"signing failed: {p.stderr.strip()[:200]}")
    return notes
