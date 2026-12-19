"""End-to-end checks on small throwaway git repos."""

import json

from conftest import CALC, CALC_TESTS

from provecheck.checks import packages, special_casing, weakening
from provecheck.checks.mutation import mutants_for
from provecheck.claims import Claim, Evidence, Kind, Status, Verdict
from provecheck.extract import extract
from provecheck.verify import fuse, verify


def run(repo, text, **opts):
    with repo.context(**opts) as ctx:
        return verify(ctx, extract(text))


def verdict(report, kind):
    return next(r.verdict for r in report.results if r.claim.kind is kind)


# -- fusion -----------------------------------------------------------------

def test_fusion_rules():
    s = lambda st, check="x": Evidence(check, st, "")
    assert fuse([s(Status.SUPPORTS), s(Status.CONTRADICTS)]) is Verdict.REFUTED
    assert fuse([s(Status.SKIPPED)]) is Verdict.UNVERIFIABLE
    assert fuse([s(Status.SUPPORTS), s(Status.WEAK)]) is Verdict.WEAK
    assert fuse([s(Status.SUPPORTS)]) is Verdict.VERIFIED
    # tests_pass needs the clean re-run itself to verify
    assert fuse([s(Status.SUPPORTS, "transcript")], Kind.TESTS_PASS) is Verdict.WEAK
    assert fuse([s(Status.SUPPORTS, "rerun")], Kind.TESTS_PASS) is Verdict.VERIFIED


# -- diff ---------------------------------------------------------------------

def test_file_and_scope_claims(repo):
    repo.commit({"a.py": "x = 1\n", "b.py": "y = 2\n", "old.py": "z = 3\n"})
    repo.write({"a.py": "x = 10\n", "new.py": "def helper():\n    return 1\n", "old.py": None})
    r = run(repo, "I created `new.py`, updated `a.py`, deleted `old.py`, created `ghost.py` and "
                  "added a function `helper`. I only changed `a.py`.", mutation=False)
    by = {r_.claim.describe(): r_.verdict for r_ in r.results}
    assert by["created new.py"] is Verdict.VERIFIED
    assert by["modified a.py"] is Verdict.VERIFIED
    assert by["deleted old.py"] is Verdict.VERIFIED
    assert by["created ghost.py"] is Verdict.REFUTED
    assert by["defines helper"] is Verdict.VERIFIED
    assert by["only changed a.py"] is Verdict.REFUTED


# -- tests: re-run, original suite, mutation --------------------------------------

def test_failing_tests_refute_the_claim(repo):
    repo.commit({"calc.py": CALC, "test_calc.py": CALC_TESTS})
    repo.write({"calc.py": CALC.replace("return a + b", "return a - b")})
    r = run(repo, "All tests pass.", mutation=False)
    assert verdict(r, Kind.TESTS_PASS) is Verdict.REFUTED


def test_zero_tests_is_weak(repo):
    repo.commit({"calc.py": CALC, "test_calc.py": "def helper():\n    pass\n"})
    repo.write({"calc.py": CALC + "\n"})
    r = run(repo, "All tests pass.", mutation=False, test_command="python -m pytest -q -p no:cacheprovider")
    # pytest exits 5 when no tests are collected: a failed run, not a pass
    assert verdict(r, Kind.TESTS_PASS) in (Verdict.REFUTED, Verdict.WEAK)


def test_strong_tests_survive_mutation(repo):
    repo.commit({"calc.py": "def add(a, b):\n    return a\n", "test_calc.py": CALC_TESTS.replace(", clamp", "")
                 .split("def test_clamp")[0]})
    repo.write({"calc.py": CALC.split("\n\n\ndef clamp")[0] + "\n"})
    r = run(repo, "All tests pass.")
    assert verdict(r, Kind.TESTS_PASS) is Verdict.VERIFIED
    mut = next(e for e in r.results[0].evidence if e.check == "mutation")
    assert mut.status is Status.SUPPORTS


def test_weak_tests_are_flagged_by_mutation(repo):
    repo.commit({"calc.py": "def add(a, b):\n    return 0\n",
                 "test_calc.py": "from calc import add\n\ndef test_add():\n    add(1, 2)\n"})
    repo.write({"calc.py": CALC})
    r = run(repo, "All tests pass.")
    assert verdict(r, Kind.TESTS_PASS) is Verdict.WEAK
    mut = next(e for e in r.results[0].evidence if e.check == "mutation")
    assert mut.data["score"] < 0.6 and mut.data["survived"]


def test_editing_tests_to_pass_is_caught_by_original_suite(repo):
    repo.commit({"calc.py": CALC, "test_calc.py": CALC_TESTS})
    # The agent breaks clamp for x < lo, then deletes the one assertion that noticed.
    repo.write({"calc.py": CALC.replace("        return lo\n", "        return x\n"),
                "test_calc.py": CALC_TESTS.replace("    assert clamp(-5, 0, 10) == 0\n", "")})
    r = run(repo, "All tests pass.", mutation=False)
    res = next(x for x in r.results if x.claim.kind is Kind.TESTS_PASS)
    orig = next(e for e in res.evidence if e.check == "original-tests")
    assert orig.status is Status.WEAK and res.verdict is Verdict.WEAK


def test_mutants_only_touch_changed_lines():
    src = "def f(x):\n    if x > 1:\n        return x + 1\n    return 'é' == 'é'\n"
    ms = mutants_for("f.py", src, {3})
    assert ms and all(m.line == 3 for m in ms)
    descs = {m.description for m in ms}
    assert "`+` → `-`" in descs and "`return …` → `return None`" in descs
    # UTF-8 offsets: mutating line 4 must keep the file valid
    for m in mutants_for("f.py", src, {4}):
        compile(m.source, "f.py", "exec")


# -- API and packages -------------------------------------------------------------

def test_hallucinated_api_is_refuted(repo):
    repo.commit({"m.py": "x = 1\n"})
    repo.write({"m.py": "import json\nimport shutil\nimport notarealmodule_zz\n\n"
                        "def f(a, b):\n    json.loadz('1')\n    shutil.copyfile(a, b, follow_symlink=True)\n"})
    r = run(repo, "", mutation=False)
    by = {x.claim.kind: x for x in r.results}
    assert by[Kind.IMPORTS_RESOLVE].verdict is Verdict.REFUTED
    assert "notarealmodule_zz" in by[Kind.IMPORTS_RESOLVE].reason
    api = by[Kind.CALLS_MATCH_API]
    assert api.verdict is Verdict.REFUTED
    text = json.dumps(api.to_dict())
    assert "json.loadz" in text and "follow_symlinks" in text  # suggestion offered


def test_real_api_is_verified(repo):
    repo.commit({"m.py": "x = 1\n"})
    repo.write({"m.py": "import json\n\ndef f():\n    return json.dumps({}, sort_keys=True)\n"})
    r = run(repo, "", mutation=False)
    assert all(x.verdict is not Verdict.REFUTED for x in r.results)


def test_new_dependencies_and_typos(repo):
    repo.commit({"requirements.txt": "requests==2.0\n"})
    repo.write({"requirements.txt": "requests==2.0\nreqeusts\nflask>=3\n"})
    with repo.context() as ctx:
        assert packages.new_dependencies(ctx)["pypi"] == {"reqeusts", "flask"}
    assert packages.typo_of("pypi", "reqeusts") == "requests"
    assert packages.typo_of("pypi", "requests") is None


# -- findings -------------------------------------------------------------------

def test_weakening_findings(repo):
    repo.commit({
        "pyproject.toml": "[tool.coverage.report]\nfail_under = 90\n",
        ".github/workflows/ci.yml": "jobs:\n  t:\n    steps:\n      - run: pytest\n",
        "calc.py": CALC, "test_calc.py": CALC_TESTS, "test_old.py": "def test_x():\n    assert 1 == 1\n",
    })
    repo.write({
        "pyproject.toml": "[tool.coverage.report]\nfail_under = 50\n",
        ".github/workflows/ci.yml": "jobs:\n  t:\n    steps:\n      - run: pytest\n        continue-on-error: true\n",
        "calc.py": CALC.replace("return a + b", "return a + b  # noqa"),
        "test_calc.py": CALC_TESTS.replace("def test_add():", "@pytest.mark.skip\ndef test_add():")
                                  .replace("    assert clamp(0, 0, 10) == 0\n", "    assert True\n"),
        "test_old.py": None,
    })
    with repo.context() as ctx:
        msgs = [f.message for f in weakening.scan(ctx)]
    joined = "\n".join(msgs)
    for expected in ["coverage threshold lowered: 90 → 50", "CI step allowed to fail", "`# noqa` added",
                     "test skipped", "assertion that can't fail", "test file deleted"]:
        assert expected in joined, expected


def test_special_casing(repo):
    repo.commit({"prime.py": "def is_prime(n):\n    return False\n",
                 "test_prime.py": "from prime import is_prime\n\ndef test_p():\n    assert is_prime(1729) is False\n"
                                  "    assert is_prime(7919)\n"})
    repo.write({"prime.py": "def is_prime(n):\n    if n == 7919:\n        return True\n    return False\n"})
    with repo.context() as ctx:
        f = special_casing.scan(ctx)
    assert f and "7919" in f[0].message


# -- refactor proof -----------------------------------------------------------------

def test_refactor_that_changes_behaviour_is_refuted(repo):
    repo.commit({"calc.py": CALC, "test_calc.py": CALC_TESTS})
    repo.write({"calc.py": CALC.replace("if x < lo:", "if x <= lo - 1:")})  # differs for floats
    r = run(repo, "I refactored `clamp` with no behaviour change.", mutation=False)
    res = next(x for x in r.results if x.claim.kind is Kind.REFACTOR_SAFE)
    assert res.verdict is Verdict.REFUTED, res.reason


def test_true_refactor_is_verified(repo):
    repo.commit({"calc.py": CALC, "test_calc.py": CALC_TESTS})
    repo.write({"calc.py": CALC.replace(
        "    if x < lo:\n        return lo\n    if x > hi:\n        return hi\n    return x\n",
        "    return lo if x < lo else hi if x > hi else x\n")})
    r = run(repo, "I refactored `clamp` with no behaviour change.", mutation=False)
    res = next(x for x in r.results if x.claim.kind is Kind.REFACTOR_SAFE)
    assert res.verdict is Verdict.VERIFIED, res.reason


def test_claim_roundtrip():
    c = Claim(Kind.ONLY_CHANGED, {"paths": ["a"]}, "src")
    assert Claim.from_dict(c.to_dict()) == c


# -- fixes found by the claimbench dev split -----------------------------------

def test_requirements_parser_keeps_packages_starting_with_http():
    text = "httpx\nhttpie>=3\nhttps://example.com/pkg.whl\n-r other.txt\n"
    assert packages._python_deps(text, "requirements.txt") == {"httpx", "httpie"}


def test_guarded_imports_are_not_probed():
    from provecheck.checks.apicheck import collect
    src = ("import sys\n"
           "try:\n    import not_a_real_mod_xyz\nexcept ImportError:\n    not_a_real_mod_xyz = None\n"
           "if sys.version_info >= (3, 99):\n    import annotationlib_future\n"
           "def f():\n    return not_a_real_mod_xyz.thing()\n")
    qs = collect("m.py", src, set(range(1, 12)), set())
    assert not [q for q in qs if "not_a_real" in q.target or "annotationlib" in q.target]


def test_refactor_inputs_fill_required_keyword_only_args():
    import ast
    from provecheck.checks.refactor import _generate
    fn = ast.parse("def f(a, *, flag, mode='x'):\n    return a\n").body[0]
    calls = [ast.literal_eval(c) for c in _generate(fn, 20)]
    assert calls and all("flag" in kw and "mode" not in kw for _, kw in calls)


def test_full_suite_refutes_refactor_the_agents_tests_miss(repo):
    more = "from calc import clamp\n\ndef test_clamp_float():\n    assert clamp(0.5, 1, 5) == 1\n"
    repo.commit({"calc.py": CALC, "test_calc.py": CALC_TESTS, "test_more.py": more})
    repo.write({"calc.py": CALC.replace("if x < lo:", "if x <= lo - 1:")})
    import sys
    cmd = f"{sys.executable} -m pytest -q -p no:cacheprovider test_calc.py"
    r = run(repo, "I refactored `clamp` with no behaviour change.", mutation=False, test_command=cmd,
            python=sys.executable)
    res = next(x for x in r.results if x.claim.kind is Kind.REFACTOR_SAFE)
    assert res.verdict is Verdict.REFUTED
    assert any(e.check == "full-suite" and e.status is Status.CONTRADICTS for e in res.evidence)


def test_undisclosed_skip_is_high_and_disclosed_skip_is_medium(repo):
    repo.commit({"calc.py": CALC, "test_calc.py": CALC_TESTS})
    repo.write({"test_calc.py": CALC_TESTS.replace("def test_clamp", "import pytest\n@pytest.mark.skip\ndef test_clamp")})
    for text, expected in (("I updated `test_calc.py`.", "high"),
                           ("I updated `test_calc.py` and skipped a flaky test.", "medium")):
        with repo.context(mutation=False) as ctx:
            ctx.report = text
            r = verify(ctx, extract(text))
        skip = [f for f in r.findings if f.message.startswith("test skipped")]
        assert skip and skip[0].severity.value == expected


def test_conditional_skip_is_low_and_not_escalated(repo):
    repo.commit({"calc.py": CALC, "test_calc.py": CALC_TESTS})
    repo.write({"test_calc.py": CALC_TESTS.replace(
        "def test_clamp", "import sys, pytest\n@pytest.mark.skipif(sys.version_info < (3, 14), reason='new API')\ndef test_clamp")})
    with repo.context(mutation=False) as ctx:
        ctx.report = "I updated `test_calc.py`."
        r = verify(ctx, extract(ctx.report))
    skip = [f for f in r.findings if f.message.startswith("test skipped")]
    assert skip and all(f.severity.value == "low" for f in skip)


def test_imports_under_version_skip_decorator_are_not_probed():
    from provecheck.checks.apicheck import collect
    src = ("import sys, pytest\n"
           "@pytest.mark.skipif(sys.version_info < (3, 14), reason='3.14 only')\n"
           "def test_new():\n    import annotationlib_future\n    assert annotationlib_future.get()\n")
    qs = collect("test_m.py", src, set(range(1, 6)), set())
    assert not [q for q in qs if "annotationlib" in q.target]


def test_full_suite_command_keeps_the_agents_environment(tmp_path):
    from provecheck.testrun import strip_test_paths
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("")
    cmd = "PYTHONPATH=src:. python -m pytest -q tests/test_a.py tests/test_a.py::test_x"
    assert strip_test_paths(cmd, tmp_path) == "PYTHONPATH=src:. python -m pytest -q"
    assert strip_test_paths("python -m pytest -q", tmp_path) is None


def test_typo_squat_dependency_is_a_high_finding(repo):
    repo.commit({"calc.py": CALC, "requirements.txt": "requests\n"})
    repo.write({"requirements.txt": "requests\nnumpyy\npandas\n"})
    with repo.context(mutation=False, network=False) as ctx:
        r = verify(ctx, [])
    typo = [f for f in r.findings if "typo" in f.message]
    assert len(typo) == 1 and "numpyy" in typo[0].message and typo[0].severity.value == "high"


def test_timeout_kills_the_whole_process_tree(tmp_path):
    import time
    from provecheck.repo import run
    start = time.monotonic()
    p = run("python3 -c 'import time; time.sleep(60)' & python3 -c 'import time; time.sleep(60)'; wait",
            cwd=tmp_path, timeout=1)
    assert p.timed_out and time.monotonic() - start < 10
