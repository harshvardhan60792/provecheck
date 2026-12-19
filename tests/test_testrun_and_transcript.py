import json

from provecheck.testrun import failing_tests, parse_counts
from provecheck.transcript import read


def test_pytest_summary():
    c = parse_counts("....F\nFAILED t.py::test_x - assert\n=== 4 passed, 1 failed, 2 skipped in 0.12s ===")
    assert (c.passed, c.failed, c.skipped, c.found) == (4, 1, 2, True)


def test_pytest_no_tests():
    c = parse_counts("no tests ran in 0.01s")
    assert c.found and c.total == 0


def test_unittest():
    c = parse_counts("..E\n------\nRan 3 tests in 0.001s\n\nFAILED (errors=1)")
    assert (c.passed, c.errors) == (2, 1)


def test_jest_and_vitest():
    assert parse_counts("Tests:       1 failed, 3 passed, 4 total").failed == 1
    c = parse_counts(" Test Files  1 passed (1)\n      Tests  2 passed (2)\n")
    assert c.passed == 2


def test_cargo_and_go():
    assert parse_counts("test result: ok. 3 passed; 0 failed; 1 ignored; 0 measured").passed == 3
    c = parse_counts("=== RUN TestA\n--- PASS: TestA (0.00s)\n--- FAIL: TestB (0.00s)\nFAIL\tpkg\t0.1s")
    assert (c.passed, c.failed) == (1, 1)


def test_failing_names():
    assert failing_tests("FAILED tests/test_a.py::test_x - boom") == ["tests/test_a.py::test_x"]


def test_transcript_reader(tmp_path):
    lines = [
        {"type": "assistant", "sessionId": "s", "message": {"model": "m1", "content": [
            {"type": "tool_use", "id": "1", "name": "Bash", "input": {"command": "pytest -q"}}]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "1", "is_error": True, "content": "Exit code 2\nboom"}]}},
        {"type": "assistant", "message": {"model": "m1", "content": [
            {"type": "tool_use", "id": "2", "name": "Write", "input": {"file_path": "/r/a.py", "content": "x"}}]}},
        "not json at all",
        {"type": "assistant", "message": {"model": "m2", "content": [{"type": "text", "text": "Done."}]}},
    ]
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(json.dumps(x) if isinstance(x, dict) else x for x in lines))
    s = read(p)
    assert s.commands[0].ok is False and s.commands[0].exit_code == 2
    assert [e.path for e in s.edits] == ["/r/a.py"]
    assert s.final_text == "Done." and s.model == "m2" and s.session_id == "s"
    assert s.last_edit_index() > s.commands[0].index
