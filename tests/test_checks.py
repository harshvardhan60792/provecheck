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
