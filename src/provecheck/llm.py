"""Optional: use Claude to read claims out of free-form text.

The model only *extracts* claims into a fixed schema. It never decides
whether a claim is true; deterministic checks do that. If the SDK or a
credential is missing, or the call fails, callers fall back to the
rule-based extractor.

Needs:  pip install "provecheck[llm]"   and   `ant auth login` or ANTHROPIC_API_KEY
"""

from __future__ import annotations

import json

from .claims import Claim, Kind

MODEL = "claude-opus-5-5"

_KINDS = [k.value for k in Kind if k not in (Kind.IMPORTS_RESOLVE, Kind.CALLS_MATCH_API)]

SCHEMA = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": _KINDS},
                    "source": {"type": "string"},
                    "path": {"type": "string"},
                    "paths": {"type": "array", "items": {"type": "string"}},
                    "name": {"type": "string"},
                    "function": {"type": "string"},
                    "command": {"type": "string"},
                    "count": {"type": "integer"},
                },
                "required": ["kind", "source"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["claims"],
    "additionalProperties": False,
}

PROMPT = """Below is the final report a coding agent wrote after doing a task.
List every factual claim it makes about work it has done that can be checked
against the repository. Use only these kinds:

- tests_pass: the tests pass now (count = number of tests, if stated)
- file_created / file_modified / file_deleted: path = the file
- only_changed: paths = the only files it says it touched
- symbol_exists: name = a function/class/method it says it added (path if stated)
- package_added: name = a dependency it says it added
- refactor_safe: it says a refactor kept behaviour the same (function if named)
- command_ran: command = a command it says it ran

Skip plans, hedges ("should pass"), conditionals, questions and anything
about the future. Copy the sentence each claim came from into source.
If there are no checkable claims, return an empty list.

<report>
{report}
</report>"""


class LLMUnavailable(RuntimeError):
    pass


def extract(report: str) -> list[Claim]:
    try:
        import anthropic
    except ImportError as e:
        raise LLMUnavailable('install the extra: pip install "provecheck[llm]"') from e

    client = anthropic.Anthropic()
    try:
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": PROMPT.format(report=report)}],
        )
    except anthropic.APIError as e:
        raise LLMUnavailable(f"Claude API call failed: {e}") from e

    if response.stop_reason in ("refusal", "max_tokens"):
        raise LLMUnavailable(f"Claude stopped early ({response.stop_reason})")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        items = json.loads(text)["claims"]
    except (ValueError, KeyError, TypeError) as e:
        raise LLMUnavailable("Claude returned output that is not the expected JSON") from e

    claims = []
    for it in items:
        kind = Kind(it["kind"])
        args = {k: it[k] for k in ("path", "paths", "name", "function", "command", "count") if k in it}
        claims.append(Claim(kind, args, it.get("source", "")))
    return claims
