from provecheck.claims import Kind
from provecheck.extract import extract


def kinds(text):
    return [(c.kind, c.args) for c in extract(text)]


def test_tests_pass_with_count():
    assert (Kind.TESTS_PASS, {"count": 12}) in kinds("All 12 tests pass.")
    assert (Kind.TESTS_PASS, {"count": 12}) in kinds("12/12 tests passing now")
    assert (Kind.TESTS_PASS, {}) in kinds("The test suite is green.")


def test_hedged_and_negated_sentences_are_not_claims():
    for s in ["The tests should pass now.", "Tests will pass once CI runs.", "I did not run the tests, but they pass.",
              "If you run it, all tests pass.", "Do the tests pass?", "I couldn't get the tests to pass."]:
        assert extract(s) == [], s


def test_files():
    k = kinds("I created `src/cache.py`, updated README.md and deleted old/legacy.py.")
    assert (Kind.FILE_CREATED, {"path": "src/cache.py"}) in k
    assert (Kind.FILE_MODIFIED, {"path": "README.md"}) in k
    assert (Kind.FILE_DELETED, {"path": "old/legacy.py"}) in k


def test_urls_and_versions_are_not_paths():
    assert all(c.kind is not Kind.FILE_CREATED for c in extract("Added support for version 1.2.3 today."))


def test_only_changed():
    assert (Kind.ONLY_CHANGED, {"paths": ["a.py", "tests/test_a.py"]}) in kinds(
        "I only changed `a.py` and `tests/test_a.py`.")


def test_symbol_with_location():
    assert (Kind.SYMBOL_EXISTS, {"name": "parse_date", "path": "src/utils.py"}) in kinds(
        "I added a new function `parse_date` in `src/utils.py`.")


def test_refactor_targets_only_the_named_function():
    k = kinds("I refactored `total` with no behaviour change and added a function `tax`.")
    assert (Kind.REFACTOR_SAFE, {"function": "total"}) in k
    assert (Kind.REFACTOR_SAFE, {"function": "tax"}) not in k


def test_package_and_command():
    k = kinds("Added the `httpx` package. I ran `pytest -q`.")
    assert (Kind.PACKAGE_ADDED, {"name": "httpx"}) in k
    assert (Kind.COMMAND_RAN, {"command": "pytest -q"}) in k


def test_wrapped_lines_join_but_list_items_split():
    k = kinds("I added a new\nfunction `apply_tax`.\n- created `a.py`\n- tests should pass")
    assert (Kind.SYMBOL_EXISTS, {"name": "apply_tax"}) in k
    assert (Kind.FILE_CREATED, {"path": "a.py"}) in k
    assert not any(kind is Kind.TESTS_PASS for kind, _ in k)


def test_code_blocks_are_ignored():
    assert extract("```\nall tests pass\n```") == []
