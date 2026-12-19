"""The Stop hook loop, the MCP server and the CLI."""

import io
import json

from conftest import CALC, CALC_TESTS

from provecheck import hook, mcp_server
from provecheck.cli import main
from provecheck.context import Options


def hook_input(repo, message, prompt="p1"):
    return {"session_id": "s1", "prompt_id": prompt, "cwd": str(repo.path), "hook_event_name": "Stop",
            "stop_hook_active": False, "last_assistant_message": message}


def test_hook_blocks_then_hands_over(repo):
    repo.commit({"calc.py": CALC, "test_calc.py": CALC_TESTS})
    repo.write({"calc.py": CALC + "\n"})
    opts = Options(mutation=False, network=False)
    data = hook_input(repo, "I created `docs/guide.md`.")
    first = hook.handle(data, max_attempts=2, options=opts)
    assert first["decision"] == "block" and "docs/guide.md does not exist" in first["reason"]
    second = hook.handle(data, max_attempts=2, options=opts)
    assert second["decision"] == "block"
    third = hook.handle(data, max_attempts=2, options=opts)
    assert "decision" not in third and "please review" in third["systemMessage"]
    # a new prompt starts a fresh count
    assert hook.handle(hook_input(repo, "I created `docs/guide.md`.", "p2"), 2, options=opts)["decision"] == "block"
    assert (repo.path / ".provecheck" / "last-report.md").exists()


def test_hook_passes_true_claims(repo):
    repo.commit({"calc.py": CALC, "test_calc.py": CALC_TESTS})
    repo.write({"calc.py": CALC + "\n\ndef sub(a, b):\n    return a - b\n"})
    out = hook.handle(hook_input(repo, "I added a function `sub`. All tests pass."),
                      options=Options(mutation=False, network=False))
    assert "decision" not in out and "0 refuted" in out["systemMessage"]


def test_hook_blocks_on_high_finding_without_refuted_claim(repo):
    repo.commit({"calc.py": CALC, "test_calc.py": CALC_TESTS})
    repo.write({"test_calc.py": CALC_TESTS + "\n\ndef test_extra():\n    assert True\n"})
    out = hook.handle(hook_input(repo, "I updated `test_calc.py`."), options=Options(mutation=False, network=False))
    assert out["decision"] == "block" and "assert True" in out["reason"]


def test_hook_silent_when_nothing_to_check(repo):
    repo.commit({"a.py": "x = 1\n"})
    assert hook.handle(hook_input(repo, "Hello! How can I help?")) is None


def test_mcp_protocol(repo, monkeypatch):
    repo.commit({"a.py": "x = 1\n"})
    monkeypatch.setenv("PROVECHECK_REPO", str(repo.path))
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "file_claims", "arguments": {
            "claims": [{"kind": "file_created", "path": "b.py"}]}}},
        {"jsonrpc": "2.0", "id": 4, "method": "nope"},
    ]
    out = io.StringIO()
    mcp_server.serve(io.StringIO("\n".join(json.dumps(m) for m in msgs) + "\n"), out)
    replies = [json.loads(l) for l in out.getvalue().splitlines()]
    assert [r["id"] for r in replies] == [1, 2, 3, 4]  # no reply to the notification
    assert {t["name"] for t in replies[1]["result"]["tools"]} == {"file_claims", "verify_claims"}
    assert replies[2]["result"]["isError"] is False
    assert replies[3]["error"]["code"] == -32601
    filed = json.loads((repo.path / ".provecheck" / "claims.json").read_text())
    assert filed["claims"][0]["kind"] == "file_created"


def test_cli_exit_codes_and_json(repo, capsys):
    repo.commit({"calc.py": CALC, "test_calc.py": CALC_TESTS})
    repo.write({"calc.py": CALC + "\n"})
    assert main(["check", "--repo", str(repo.path), "-m", "I modified `calc.py`.", "--no-mutation", "--offline"]) == 0
    capsys.readouterr()
    assert main(["check", "--repo", str(repo.path), "-m", "I created `x.py`.", "--no-mutation", "--offline",
                 "--format", "json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["REFUTED"] == 1


def test_init_writes_project_config(repo):
    repo.commit({"a.py": "x = 1\n"})
    assert main(["init", "--repo", str(repo.path)]) == 0
    settings = json.loads((repo.path / ".claude" / "settings.json").read_text())
    assert "provecheck hook" in settings["hooks"]["Stop"][0]["hooks"][0]["command"]
    assert json.loads((repo.path / ".mcp.json").read_text())["mcpServers"]["provecheck"]["args"] == ["mcp"]
    main(["init", "--repo", str(repo.path)])  # idempotent
    settings = json.loads((repo.path / ".claude" / "settings.json").read_text())
    assert len(settings["hooks"]["Stop"]) == 1
