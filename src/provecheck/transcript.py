"""Read a Claude Code session transcript (JSONL).

Claude Code's docs say the transcript format is internal and can change
between releases. So this reader is defensive: it takes only a few
fields, skips any line it doesn't understand, and never raises on bad
input. The Stop hook gets the agent's final message from the documented
`last_assistant_message` field instead of from here.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash"}


@dataclass
class Command:
    index: int
    command: str
    ok: bool | None          # None = no result recorded
    exit_code: int | None
    output: str
    origin: str = "main"


@dataclass
class EditEvent:
    index: int
    path: str
    tool: str
    origin: str = "main"


@dataclass
class TextEvent:
    index: int
    text: str
    origin: str = "main"


@dataclass
class Session:
    path: Path | None = None
    commands: list[Command] = field(default_factory=list)
    edits: list[EditEvent] = field(default_factory=list)
    texts: list[TextEvent] = field(default_factory=list)
    models: list[str] = field(default_factory=list)
    session_id: str = ""
    cwd: str = ""

    @property
    def final_text(self) -> str:
        return self.texts[-1].text if self.texts else ""

    @property
    def model(self) -> str:
        return self.models[-1] if self.models else ""

    def last_edit_index(self) -> int:
        return max((e.index for e in self.edits), default=-1)


def project_dir_for(cwd: str | Path) -> Path:
    mangled = re.sub(r"[^A-Za-z0-9]", "-", str(Path(cwd).resolve()))
    return Path.home() / ".claude" / "projects" / mangled


def latest_transcript(cwd: str | Path) -> Path | None:
    d = project_dir_for(cwd)
    files = sorted(d.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def _read_lines(path: Path):
    try:
        with open(path, errors="replace") as f:
            for raw in f:
                try:
                    yield json.loads(raw)
                except ValueError:
                    continue
    except OSError:
        return


def read(path: str | Path, include_subagents: bool = True) -> Session:
    path = Path(path)
    s = Session(path=path)
    counter = [0]
    _read_into(s, path, "main", counter)
    if include_subagents:
        sub = path.with_suffix("") / "subagents"
        if sub.is_dir():
            for p in sorted(sub.rglob("*.jsonl")):
                _read_into(s, p, f"subagent:{p.stem}", counter)
    return s


def _read_into(s: Session, path: Path, origin: str, counter: list[int]) -> None:
    pending: dict[str, Command] = {}
    for d in _read_lines(path):
        if not isinstance(d, dict):
            continue
        s.session_id = s.session_id or d.get("sessionId", "")
        s.cwd = s.cwd or d.get("cwd", "")
        msg = d.get("message") if isinstance(d.get("message"), dict) else {}
        content = msg.get("content")
        kind = d.get("type")

        if kind == "assistant":
            model = msg.get("model")
            if model and (not s.models or s.models[-1] != model):
                s.models.append(model)
            for b in content if isinstance(content, list) else []:
                if not isinstance(b, dict):
                    continue
                counter[0] += 1
                if b.get("type") == "text" and b.get("text", "").strip() and origin == "main":
                    s.texts.append(TextEvent(counter[0], b["text"], origin))
                elif b.get("type") == "tool_use":
                    name, inp = b.get("name", ""), b.get("input") or {}
                    if name in SHELL_TOOLS and isinstance(inp.get("command"), str):
                        cmd = Command(counter[0], inp["command"], None, None, "", origin)
                        s.commands.append(cmd)
                        pending[b.get("id", "")] = cmd
                    elif name in EDIT_TOOLS:
                        p = inp.get("file_path") or inp.get("notebook_path")
                        if isinstance(p, str):
                            s.edits.append(EditEvent(counter[0], p, name, origin))

        elif kind == "user" and isinstance(content, list):
            extra = d.get("toolUseResult") if isinstance(d.get("toolUseResult"), dict) else {}
            for b in content:
                if not (isinstance(b, dict) and b.get("type") == "tool_result"):
                    continue
                cmd = pending.pop(b.get("tool_use_id", ""), None)
                if cmd is None:
                    continue
                text = b.get("content") if isinstance(b.get("content"), str) else _text_of(b.get("content"))
                out = (extra.get("stdout") or "") + (("\n" + extra["stderr"]) if extra.get("stderr") else "")
                cmd.output = out or text or ""
                if b.get("is_error"):
                    m = re.search(r"Exit code (\d+)", text or "")
                    cmd.exit_code = int(m.group(1)) if m else 1
                    cmd.ok = False
                elif extra.get("interrupted"):
                    cmd.ok = None
                else:
                    cmd.exit_code, cmd.ok = 0, True
