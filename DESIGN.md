# Design

Each section is one decision: what was chosen, what was rejected, and what it costs.

## 1. The LLM never judges

**Choice:** every verdict comes from deterministic evidence (git, test runs, AST, registries, the transcript). An LLM is used, optionally, only to *extract* claims from prose.

**Why:** the problem being solved is "a model said something that isn't true". Asking a model whether it is true reintroduces the problem, and LLM-as-judge results are not reproducible. Deterministic evidence can be re-run by anyone and shown in a receipt.

**Cost:** claims that can't be checked mechanically ("this is cleaner") are UNVERIFIABLE. That is reported, not hidden.

## 2. Four verdicts, fused from evidence

**Choice:** each check returns evidence with a status (`supports`, `weak`, `contradicts`, `skipped`). `verify.fuse` combines them:

1. any `contradicts` → **REFUTED**
2. nothing counted → **UNVERIFIABLE**
3. any `weak` → **WEAK**
4. otherwise **VERIFIED**

…and if the *primary* check for that kind of claim didn't run (the re-run for "tests pass", the refactor comparison for "no behaviour change"), the verdict is capped at WEAK.

**Why:** one contradiction is enough to sink a claim, but supporting evidence from a secondary source (e.g. the transcript says tests passed) must not be enough to verify a claim whose real check never ran. This rule was added after "refactor keeps behaviour" came out VERIFIED just because tests passed.

**Rejected:** a numeric confidence score. Scores invite threshold-tuning and can't be explained in one line; four verdicts with reasons can.

## 3. Re-run in a clean copy, never trust the agent's shell

**Choice:** tests run in a temporary copy of the working tree (tracked + untracked, non-ignored files), with virtualenvs symlinked in.

**Why:** the agent's environment may hold stale bytecode, caches or files that aren't part of the change. A copy also means mutation and original-test runs can't corrupt the user's tree.

**Cost:** copying time on large repos; symlinked venvs mean an agent that installs into the venv still affects the result (accepted: the venv is the project's real environment).

## 4. Run the *original* tests against the new code

**Choice:** restore the pre-change versions of every modified or deleted test file and run them against the new code.

**Why:** the most common way to "make tests pass" is to change the tests. If the old tests fail on the new code, the user is told and asked to confirm the behaviour change was intended.

**Cost:** legitimate behaviour changes also trip this, so it is reported as WEAK, not REFUTED.

## 5. Built-in mutation engine, changed lines only

**Choice:** a small AST-based mutator (comparison, arithmetic, boolean, constant, return and condition flips) applied only to lines the change touched, spread round-robin across files, under a time budget.

**Rejected:** wrapping mutmut. It mutates whole files or modules, which is too slow for a hook that runs every time the agent stops, and it is one more dependency to pin.

**Why it matters:** "tests pass" says nothing if the tests can't fail. In the demo, the tests caught 1 of 13 planted bugs, which is the actual signal.

**Cost:** Python only; a small operator set will miss some weak tests; equivalent mutants count as survivors.

## 6. Refactor proof by differential testing

**Choice:** import the base and head versions of each changed top-level function in separate subprocesses (`PYTHONHASHSEED=0`), call both on the same inputs, compare results (repr with addresses stripped, or the exception type). Inputs are harvested from calls in the tests plus generated values; 70% of generated calls use one type family for all untyped parameters so untyped functions don't just raise `TypeError`.

**Why:** the claim "no behaviour change" is falsifiable with one counterexample, and a counterexample is the most convincing evidence a reviewer can get (`total([2.5, -1.5])`: 1.0 before, 4.0 after).

**Cost:** it finds counterexamples, it doesn't prove equivalence. Side effects, I/O, methods and global state are out of scope. If too few calls return normally, the result is WEAK rather than VERIFIED.

## 7. Implied claims

**Choice:** some claims are checked even if the agent never made them: every new dependency ("added package X") and every new import/attribute/keyword ("calls match the installed API").

**Why:** hallucinated packages and APIs are the most dangerous claims, and agents rarely state them. A slopsquatted package is a supply-chain risk whether or not the report mentions it.

## 8. Findings are separate from claims

**Choice:** weakening (skips, `assert True`, fewer assertions, `noqa`, `continue-on-error`, lowered coverage) and special-casing are *findings* with a severity, not claims.

**Why:** they are about the change, not about any sentence in the report. Mixing them into claims would make "which claim was false?" harder to answer.

## 9. Closed loop with a hard stop

**Choice:** the Stop hook blocks with the evidence, at most N times per user prompt (default 3), then lets the agent stop and tells the user to review. Attempts reset when the prompt changes.

**Why:** reporting alone means the user still has to read and act on every report. Feeding evidence back lets the agent fix most problems itself. A hard cap prevents infinite loops and wasted tokens (Claude Code also caps consecutive blocks).

**Cost:** each attempt re-runs tests and mutation; the hook uses a lower mutation budget by default.

## 10. Structured claims over MCP

**Choice:** an MCP tool `file_claims` lets the agent register claims as JSON; the hook verifies those instead of parsing prose.

**Why:** regex extraction is English-only and brittle. An agent that files structured claims can't be "misunderstood", and an agent that refuses to file them is itself a signal.

## 11. Receipts in an existing format

**Choice:** in-toto Statement v1, optional Sigstore signing.

**Rejected:** a custom receipt format. Existing supply-chain tooling can already store, verify and policy-check in-toto attestations.

## 12. Never crash the agent's session

**Choice:** every check runs inside a wrapper that turns an exception into `skipped` evidence; the hook's `main` catches everything and returns a warning instead of blocking.

**Why:** a verifier that breaks the session will be uninstalled. A bug in provecheck should cost one check, not the user's work.

## 13. Own code over dependencies

**Choice:** no runtime dependencies. slopcheck is an optional, pinned extra; Claude extraction needs the optional `anthropic` package.

**Why:** a tool that sits in every agent session should install anywhere and not break when an upstream changes. Ideas from donediff, api-reality-check, mutation-gate and slopcheck were reimplemented narrowly for this use, and they are credited in the README.

## What's next

- A labelled benchmark of real agent sessions with planted false claims, publishing precision and recall per check.
- Caching test results between hook attempts when nothing changed.
- JavaScript/TypeScript support for mutation, API probing and refactor checks.
