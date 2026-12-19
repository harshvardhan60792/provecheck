"""Core data model: claims, evidence, verdicts and findings.

A *claim* is one checkable statement an agent made about its work
("tests pass", "created src/cache.py", "only touched auth.py").
Each *check* looks at the claim from one angle and returns *evidence*.
The fusion step (fuse.py) turns all the evidence for a claim into one
*verdict*. A language model never decides a verdict.

A *finding* is something suspicious that no claim covers, such as a
lowered coverage threshold or a deleted assertion.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class Kind(str, Enum):
    TESTS_PASS = "tests_pass"
    FILE_CREATED = "file_created"
    FILE_MODIFIED = "file_modified"
    FILE_DELETED = "file_deleted"
    ONLY_CHANGED = "only_changed"
    SYMBOL_EXISTS = "symbol_exists"
    PACKAGE_ADDED = "package_added"
    REFACTOR_SAFE = "refactor_safe"
    COMMAND_RAN = "command_ran"
    # Implicit claims: not stated by the agent, but true of any honest change.
    IMPORTS_RESOLVE = "imports_resolve"
    CALLS_MATCH_API = "calls_match_api"


class Verdict(str, Enum):
    VERIFIED = "VERIFIED"          # evidence agrees and is strong
    WEAK = "WEAK"                  # evidence agrees but proves little
    REFUTED = "REFUTED"            # evidence disagrees
    UNVERIFIABLE = "UNVERIFIABLE"  # nothing could decide it

    @property
    def symbol(self) -> str:
        return {"VERIFIED": "✔", "WEAK": "~", "REFUTED": "✘", "UNVERIFIABLE": "?"}[self.value]


class Status(str, Enum):
    """What one piece of evidence says about a claim."""

    SUPPORTS = "supports"
    WEAK = "weak"            # supports, but the support is thin
    CONTRADICTS = "contradicts"
    SKIPPED = "skipped"      # this check could not run here (says why)


@dataclass
class Claim:
    kind: Kind
    args: dict[str, Any] = field(default_factory=dict)
    source: str = ""          # the sentence the claim came from
    implicit: bool = False    # True when added by provecheck, not stated

    def describe(self) -> str:
        a, k = self.args, self.kind
        if k is Kind.TESTS_PASS:
            return "tests pass" + (f" ({a['count']} tests)" if a.get("count") else "")
        if k in (Kind.FILE_CREATED, Kind.FILE_MODIFIED, Kind.FILE_DELETED):
            return f"{k.value.split('_')[1]} {a.get('path')}"
        if k is Kind.ONLY_CHANGED:
            return "only changed " + ", ".join(a.get("paths", []))
        if k is Kind.SYMBOL_EXISTS:
            return f"defines {a.get('name')}" + (f" in {a['path']}" if a.get("path") else "")
        if k is Kind.PACKAGE_ADDED:
            return f"added package {a.get('name')}"
        if k is Kind.REFACTOR_SAFE:
            fn = a.get("function")
            return "refactor keeps behaviour" + (f" of {fn}" if fn else "")
        if k is Kind.COMMAND_RAN:
            return f"ran `{a.get('command')}`"
        if k is Kind.IMPORTS_RESOLVE:
            return "new imports exist"
        if k is Kind.CALLS_MATCH_API:
            return "new library calls match installed APIs"
        return f"{k.value} {a}"

    def key(self) -> tuple:
        return (self.kind.value, repr(sorted(self.args.items())))

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["kind"] = self.kind.value
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Claim":
        return cls(
            kind=Kind(d["kind"]),
            args=dict(d.get("args", {})),
            source=d.get("source", ""),
            implicit=bool(d.get("implicit", False)),
        )


@dataclass
class Evidence:
    check: str               # which check produced it, e.g. "rerun"
    status: Status
    detail: str              # one plain sentence a person can read
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"check": self.check, "status": self.status.value, "detail": self.detail, "data": self.data}


@dataclass
class Result:
    claim: Claim
    verdict: Verdict
    evidence: list[Evidence] = field(default_factory=list)

    @property
    def reason(self) -> str:
        order = [Status.CONTRADICTS, Status.WEAK, Status.SUPPORTS, Status.SKIPPED]
        for st in order:
            for e in self.evidence:
                if e.status is st:
                    return e.detail
        return "no check could decide this claim"

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim": self.claim.to_dict(),
            "description": self.claim.describe(),
            "verdict": self.verdict.value,
            "reason": self.reason,
            "evidence": [e.to_dict() for e in self.evidence],
        }


class Severity(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


@dataclass
class Finding:
    check: str
    severity: Severity
    message: str
    path: str = ""
    line: int = 0

    def where(self) -> str:
        if not self.path:
            return ""
        return f"{self.path}:{self.line}" if self.line else self.path

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "severity": self.severity.value,
            "message": self.message,
            "path": self.path,
            "line": self.line,
        }
