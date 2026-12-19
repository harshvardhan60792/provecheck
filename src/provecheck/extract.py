"""Turn an agent's final report into claims.

Rule-based and English-only by design: it is fast, free, offline and
predictable. It favours precision: hedged, conditional, negated and
future-tense sentences are skipped, because "tests should pass" is not
a claim that they do. For wording the rules miss, agents can file claims
directly through the MCP server (mcp_server.py), or you can turn on the
optional Claude extractor (llm.py).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .claims import Claim, Kind

# A path-like token: has a file extension made of letters, not a URL.
_PATH = r"`?((?:[\w.-]+/)*[\w-]+(?:\.[\w-]+)*\.[A-Za-z][A-Za-z0-9]{0,6})`?"
_IDENT = r"`?([A-Za-z_][\w.]*)(?:\(\))?`?"

_SKIP = re.compile(
    r"\b(not|n't|never|no longer|should|would|could|might|may|will|won't|if|unless|"
    r"try|tried|attempt|until|once|need to|needs to|todo|expect(?:ed)?|hopefully|"
    r"assuming|haven't|hasn't|didn't|wasn't|weren't|cannot|can't|unable)\b",
    re.I,
)

TESTS = re.compile(
    r"\b(?:(?:all|the|every)\s+)?(?:(?P<a>\d+)\s*(?:/|of|out of)\s*(?P<b>\d+)\s+|(?P<n>\d+)\s+)?"
    r"(?:new\s+|existing\s+|unit\s+|integration\s+|e2e\s+)?tests?(?:\s+suite)?\s+"
    r"(?:(?:now|all|are|is|still|now all)\s+)*(?:pass(?:es|ed|ing)?|green|succeed(?:s|ed)?)\b"
    r"|\b(?P<p>\d+)\s+(?:tests?\s+)?passed\b"
    r"|\btest\s+suite\s+(?:is\s+)?(?:green|passing|passes)\b",
    re.I,
)
CREATED = re.compile(r"\b(?:created|added|wrote|new file)\s+(?:a\s+|the\s+)?(?:new\s+)?(?:file\s+|module\s+|test file\s+)?" + _PATH, re.I)
CREATED_PASSIVE = re.compile(_PATH + r"\s+(?:was|has been)\s+(?:created|added|written)", re.I)
MODIFIED = re.compile(r"\b(?:updated|modified|changed|edited|rewrote|refactored)\s+(?:the\s+)?(?:file\s+)?" + _PATH, re.I)
MODIFIED_IN = re.compile(r"\b(?:fixed|changed|updated)\s+[^.]{1,60}?\bin\s+" + _PATH, re.I)
DELETED = re.compile(r"\b(?:deleted|removed)\s+(?:the\s+)?(?:file\s+|module\s+)?" + _PATH, re.I)
ONLY = re.compile(r"\bonly\s+(?:changed|touched|modified|edited)\s+(.+)", re.I)
SYMBOL = re.compile(
    r"\b(?:added|implemented|created|wrote|introduced|defined)\s+(?:a\s+|an\s+|the\s+)?(?:new\s+)?"
    r"(?:function|method|class|helper|endpoint handler)\s+" + _IDENT, re.I)
PACKAGE = re.compile(
    r"\b(?:added|installed|introduced)\s+(?:the\s+)?`?([A-Za-z0-9][\w.-]*)`?\s+(?:package|dependency|library)\b"
    r"|\b(?:added|installed)\s+`([A-Za-z0-9][\w.-]*)`\s+(?:to|as)\b", re.I)
REFACTOR = re.compile(
    r"\brefactor\w*\b.*\b(?:no|without|zero)\s+(?:functional\s+|behaviou?r(?:al)?\s+)?changes?\b"
    r"|\bbehaviou?r\s+(?:is\s+|stays\s+|remains\s+)?(?:unchanged|preserved|the same|identical)\b"
    r"|\bpure\s+refactor\b", re.I)
REFACTOR_TARGETS = re.compile(
    r"\brefactor\w*\s+(?:the\s+)?(?:function\s+|functions\s+|method\s+)?"
    r"((?:`[A-Za-z_][\w.]*(?:\(\))?`(?:\s*(?:,|and)\s*)?)+)", re.I)
RAN = re.compile(r"\b(?:ran|executed|run)\s+`([^`]+)`", re.I)
BACKTICK_NAME = re.compile(r"`([A-Za-z_][\w.]*)(?:\(\))?`")


def _sentences(text: str) -> list[str]:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)  # drop code blocks
    # Break at sentence ends, blank lines and list items; a plain line break
    # inside a paragraph is just text wrapping and joins the two lines.
    parts = re.split(r"(?<=[.!?:])\s+|\n\s*\n|\n(?=\s*(?:[-*•]|\d+[.)])\s)|\n(?=\s*#)", text)
    parts = [re.sub(r"\s*\n\s*", " ", p) for p in parts]
    return [p.strip(" -*•\t") for p in parts if p.strip(" -*•\t")]


def _clean_path(p: str) -> str:
    return p.strip("`'\"()[],:;").lstrip("./") if not p.startswith("../") else p


def _paths_in(s: str) -> list[str]:
    return [_clean_path(m.group(1)) for m in re.finditer(_PATH, s)]


def extract(text: str) -> list[Claim]:
    claims: list[Claim] = []
    seen: set[tuple] = set()

    def add(c: Claim) -> None:
        if c.key() not in seen:
            seen.add(c.key())
            claims.append(c)

    for s in _sentences(text):
        if _SKIP.search(s) or s.endswith("?"):
            continue

        m = TESTS.search(s)
        if m:
            count = m.group("b") or m.group("n") or m.group("p")
            args = {"count": int(count)} if count else {}
            if m.group("a") and m.group("b") and m.group("a") != m.group("b"):
                args["claimed_passed"] = int(m.group("a"))
            add(Claim(Kind.TESTS_PASS, args, s))

        only = ONLY.search(s)
        if only:
            paths = _paths_in(only.group(1))
            if paths:
                add(Claim(Kind.ONLY_CHANGED, {"paths": paths}, s))
                continue  # "only changed a.py" is not also "modified a.py"

        for rx, kind in ((CREATED, Kind.FILE_CREATED), (CREATED_PASSIVE, Kind.FILE_CREATED),
                         (DELETED, Kind.FILE_DELETED), (MODIFIED, Kind.FILE_MODIFIED),
                         (MODIFIED_IN, Kind.FILE_MODIFIED)):
            for mm in rx.finditer(s):
                path = _clean_path(mm.group(1))
                if path:
                    add(Claim(kind, {"path": path}, s))

        for mm in SYMBOL.finditer(s):
            name = mm.group(1).split(".")[-1]
            args = {"name": name}
            where = re.match(r"\s*(?:to|in|inside)\s+" + _PATH, s[mm.end():], re.I)
            if where:
                args["path"] = _clean_path(where.group(1))
            add(Claim(Kind.SYMBOL_EXISTS, args, s))

        for mm in PACKAGE.finditer(s):
            name = mm.group(1) or mm.group(2)
            if name and not re.search(r"\.[A-Za-z]{1,4}$", name):
                add(Claim(Kind.PACKAGE_ADDED, {"name": name}, s))

        if REFACTOR.search(s):
            # Only names right after "refactor(ed)", e.g. "refactored `total` and `tax`".
            m_names = REFACTOR_TARGETS.search(s)
            names = BACKTICK_NAME.findall(m_names.group(1)) if m_names else []
            names = [n.split(".")[-1] for n in names if not re.search(r"\.[a-z]{1,4}$", n)]
            if names:
                for n in names:
                    add(Claim(Kind.REFACTOR_SAFE, {"function": n}, s))
            else:
                add(Claim(Kind.REFACTOR_SAFE, {}, s))

        for mm in RAN.finditer(s):
            add(Claim(Kind.COMMAND_RAN, {"command": mm.group(1)}, s))

    return claims


def load_structured(path: str | Path) -> list[Claim]:
    """Claims the agent filed itself (MCP server) or a hand-written list."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return []
    items = data.get("claims", data) if isinstance(data, dict) else data
    out = []
    for d in items if isinstance(items, list) else []:
        try:
            out.append(Claim.from_dict(d))
        except (KeyError, ValueError, TypeError):
            continue
    return out
