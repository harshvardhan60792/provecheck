# provecheck

**Make AI coding agents prove what they say they did.**

Coding agents finish with reports like *"Added `apply_tax`, refactored `total` with no behaviour change, all tests pass."* Studies and practitioners keep finding that a large share of those claims are false or unsupported. provecheck reads the report, turns each sentence into a checkable claim, and collects evidence from the repository itself: the diff, a clean re-run of the tests, mutation testing, the agent's own transcript, the package registries and the installed libraries.

Every claim gets one verdict: **VERIFIED**, **WEAK**, **REFUTED** or **UNVERIFIABLE**, each with the evidence behind it.

As a Claude Code Stop hook it closes the loop. When a claim is refuted, the agent is not allowed to stop: it gets the evidence and has to fix the work. After a few attempts it hands over to you with a report.

```
provecheck · /tmp/demo · base HEAD
2 verified · 1 weak · 4 refuted · 0 unverifiable · 2 finding(s) · 2.7s
CLAIMS
  ✔ VERIFIED     defines apply_tax
      ✔ [diff] apply_tax is defined at src/shop/pricing.py:12 in changed lines
  ✘ REFUTED      refactor keeps behaviour of total
      ✘ [refactor] total([2.5, -1.5]): before it returns 1.0, after it returns 4.0 (4 of 200 inputs differ)
      ✔ [rerun] clean re-run passed: `python -m pytest -q -p no:cacheprovider` exit 0 (3 passed)
  ✘ REFUTED      created tests/test_tax.py
      ✘ [diff] tests/test_tax.py does not exist
  ~ WEAK         tests pass (3 tests)
      ✔ [rerun] clean re-run passed: `python -m pytest -q -p no:cacheprovider` exit 0 (3 passed)
      ✔ [original-tests] with the original versions of tests/test_pricing.py restored, the tests still pass
      ~ [mutation] tests caught 1 of 13 small bugs planted in the changed lines (8%)
  ✘ REFUTED      only changed src/shop/pricing.py
      ✘ [diff] 2 other file(s) changed too: tests/test_pricing.py, requirements.txt
  ✔ VERIFIED     new library calls match installed APIs (implied)
  ✘ REFUTED      added package flask-gpt-helperz (implied)
      ✘ [packages] `flask-gpt-helperz` does not exist on pypi: likely a hallucinated package
FINDINGS
  HIGH   assertion that can't fail: `assert True`  tests/test_pricing.py:13
  MEDIUM assertions reduced: 4 → 3  tests/test_pricing.py
```

The tests passed. A tool that only re-runs tests would have said "done". This change still breaks `total` for negative prices, claims a file that doesn't exist, adds a package that doesn't exist, and weakens the test that would have caught it.

Reproduce it yourself:

```bash
examples/dishonest-agent/make_demo.sh /tmp/demo
provecheck check --repo /tmp/demo -f /tmp/demo/REPORT.txt
```

## Install

```bash
pip install -e .            # core: no dependencies, Python 3.10+
pip install -e '.[llm]'     # optional: Claude-based claim extraction
pip install -e '.[packages]'  # optional: slopcheck as a second opinion on packages
```

## Use

```bash
# Check the current change against a report (file, text, or the latest Claude Code transcript)
provecheck check -f REPORT.md
provecheck check -m "Fixed the bug in parse_date; all tests pass"
provecheck check -t latest

# Machine-readable output, CI gate, signed receipt
provecheck check -f REPORT.md --format json --fail-on refuted
provecheck check -f REPORT.md --receipt receipt.json --sign

# Wire it into Claude Code (Stop hook + MCP server) for this project
provecheck init

# Which models over-claim most, from your local history
provecheck stats
```

Exit code is 1 when the `--fail-on` threshold is hit (`refuted`, `high` or `weak`), so it works as a CI step as is.

## What it checks

| Check | Question it answers | How |
|---|---|---|
| **diff** | Did the files and symbols the agent named actually change? | git diff against the base; AST for Python, patterns for other languages |
| **rerun** | Do the tests really pass? | Runs the suite in a clean copy of the working tree, never in the agent's shell; compares test counts with what the agent saw |
| **original-tests** | Did the agent make the tests pass by editing the tests? | Restores the pre-change test files and runs them against the new code |
| **mutation** | Would these tests notice if the new code were wrong? | Plants small bugs in the changed lines only and counts how many the tests catch |
| **refactor** | Is "no behaviour change" true? | Runs old and new versions of each changed function side by side on generated and harvested inputs and reports a counterexample |
| **transcript** | Did the agent actually run what it says, and did it pass? | Reads the session transcript: exit codes, `\|\| true`, edits made after the last passing run |
| **packages** | Does the new dependency exist, and is it suspicious? | PyPI and npm registries: missing, brand-new, or one typo away from a popular package |
| **apicheck** | Do new imports, attributes and keyword arguments exist in the installed library versions? | Probes the project's own interpreter |
| **weakening** | Did the agent get to green by lowering the bar? | Skips, `assert True`, fewer assertions, deleted tests, `noqa`/`type: ignore`, `continue-on-error`, lowered coverage thresholds |
| **special-casing** | Is the code hard-coding the test's expected values? | Compares literals in new conditions against literals in the tests |

Claims that can't be checked deterministically ("cleaner", "faster") are reported as **UNVERIFIABLE**, never guessed. Checks that can't run (no tests, offline, not Python) say so, and the verdict is capped accordingly.

## The Stop hook loop

```
agent says "done" ──▶ provecheck verifies ──▶ all supported? ──▶ stop, short summary to you
                                 │
                                 └── refuted / high finding ──▶ block, send evidence back to the agent
                                                                (up to N attempts, then hand over to you)
```

`provecheck init` writes the hook to `.claude/settings.json` and the MCP server to `.mcp.json`. Over MCP the agent can also **file its claims as structured data** (`file_claims`) instead of having them parsed from prose, and run `verify_claims` itself before it reports.

## Receipts

`--receipt` writes an [in-toto](https://in-toto.io/) Statement (`predicateType: urn:provecheck:receipt:v1`) whose subjects are the git commit and a SHA-256 of the working tree, with every claim, verdict and piece of evidence. `--sign` signs it with [Sigstore cosign](https://github.com/sigstore/cosign) if it is installed. Attach it to a PR so reviewers can see what was verified, not what was said.

## How well it works

Measured on [claimbench](https://github.com/harshvardhan60792/agent-claims-bench), a benchmark of
agent reports built from real open-source commits with planted lies, where every label is proven by running
code. On its held-out test split (3,292 cases from 235 commits in 32 projects provecheck was never tuned
on), next to 21 other public tools. Brackets are 95% intervals; the four shown have the highest balanced
accuracy:

| Tool | Lies caught | Honest reports wrongly blocked |
|---|---|---|
| provecheck 0.2.1 | 94.0% (93–95) | 4.9% (3–8) |
| truth 0.3.15 | 25.1% (24–26) | 0.1% (0–0) |
| acv (`05ac1f3`) | 62.8% (59–67) | 42.2% (36–48) |
| phantom-guard 0.2.0 | 19.8% (19–20) | 0.0% |

[The full leaderboard](https://github.com/harshvardhan60792/agent-claims-bench#results-test-split-held-out)
has all 22. Most of the other tools check one or two kinds of claim on purpose, so the overall numbers
mostly measure coverage; claimbench's per-category tables compare them on their own jobs. The same author
wrote provecheck, claimbench and its report templates, which may favour provecheck's claim reader.
Counting warnings too, provecheck flags 47% of honest reports, which is why the hook blocks only on
refuted claims and high-severity findings.

It misses most deleted tests that were added in the same change, wrong keyword arguments to functions
that take `**kwargs`, and made-up function names that happen to exist elsewhere in the project. Its false
alarms come from real commits that remove or skip tests, imports in Python 2 fallback code, and refactor
checks on functions whose output changes from run to run. The failure analysis and a per-check ablation
are in claimbench's
[results/RESULTS.md](https://github.com/harshvardhan60792/agent-claims-bench/blob/main/results/RESULTS.md).
Both projects have the same author; the benchmark and its scorer don't import provecheck.

## Limits

Honest list, so you know what a VERIFIED means:

- Mutation testing, refactor equivalence, API probing and special-casing detection are **Python only**. Other languages get diff, rerun, transcript, packages and weakening checks.
- Rule-based claim extraction is **English only** and will miss unusual phrasing. `--llm` uses Claude for extraction (never for judging), and the MCP `file_claims` tool avoids parsing entirely.
- The refactor check compares top-level functions on generated inputs. It finds counterexamples; it cannot prove equivalence. Methods, side effects and I/O are out of scope.
- The hook re-runs your test suite every time the agent stops. On slow suites set `--test-timeout` and `--mutation-budget`, or use `--no-mutation`.
- The refactor check gives false alarms on functions whose output changes from run to run (randomness, temp paths).
- Claude Code's transcript format is undocumented; the reader is defensive but may need updates.

See [DESIGN.md](DESIGN.md) for every design decision and its trade-off.

## Credits

provecheck's code is its own, but its ideas stand on others' work. Thanks to:

- [donediff](https://github.com/0xelitesystem/donediff): auditing agent transcripts against what actually happened
- [api-reality-check](https://github.com/rajib2k5/api-reality-check): checking generated calls against installed library APIs
- [mutation-gate](https://github.com/godic97/mutation-gate): mutation testing as a gate on agent-written tests
- [slopcheck](https://pypi.org/project/slopcheck/): detecting hallucinated and suspicious packages (used as an optional second opinion)
- [rhdetect](https://github.com/ik-786/reward-hacking-detector) and [RewardGuard](https://github.com/Advanced-Digital-Marketing-LTDA/RewardGuard): reward-hacking detection
- [in-toto](https://in-toto.io/) and [Sigstore](https://www.sigstore.dev/): the attestation format and signing

## License

MIT
