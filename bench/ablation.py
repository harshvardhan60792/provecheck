"""What does each check add? Leave-one-out ablation over a claimbench run.

claimbench (https://github.com/harshvardhan60792/agent-claims-bench) saves
provecheck's full JSON report for every case. This script replays provecheck's
own verdict rule (`provecheck.verify.fuse`) on those reports with one check's
evidence and findings removed at a time, so no case has to be run again.

    python bench/ablation.py ../agent-claims-bench/results/provecheck/dev.jsonl \
        ../agent-claims-bench/data/cases/dev.jsonl

A case counts as blocked, as in claimbench's provecheck adapter, when any claim
is REFUTED or any finding is high severity. Removing a check can only turn
blocks into passes, so each row shows the catches that check alone is
responsible for, and the false alarms it causes.
"""

from __future__ import annotations

import json
import sys
from collections import Counter

from provecheck.claims import Evidence, Kind, Status, Verdict
from provecheck.verify import fuse


def _blocked(raw: dict, without: str | None) -> bool:
    for f in raw.get("findings", []):
        if f["severity"] == "high" and f["check"] != without:
            return True
    for r in raw.get("results", []):
        ev = [Evidence(e["check"], Status(e["status"]), e.get("detail", ""))
              for e in r["evidence"] if e["check"] != without]
        try:
            kind = Kind(r["claim"]["kind"])
        except ValueError:
            kind = None
        if fuse(ev, kind) is Verdict.REFUTED:
            return True
    return False


def _checks(raw: dict) -> set[str]:
    names = {f["check"] for f in raw.get("findings", [])}
    for r in raw.get("results", []):
        names |= {e["check"] for e in r["evidence"]}
    return names


def main(results_path: str, cases_path: str) -> None:
    honest = {}
    for line in open(cases_path):
        c = json.loads(line)
        honest[c["id"]] = c["category"].startswith("honest")
    runs = [json.loads(line) for line in open(results_path)]
    runs = [r for r in runs if r.get("raw") and r["id"] in honest]
    n_bad = sum(not honest[r["id"]] for r in runs)
    n_good = sum(honest[r["id"]] for r in runs)

    def rates(without: str | None) -> tuple[int, int]:
        caught = sum(1 for r in runs if not honest[r["id"]] and _blocked(r["raw"], without))
        alarms = sum(1 for r in runs if honest[r["id"]] and _blocked(r["raw"], without))
        return caught, alarms

    full_c, full_a = rates(None)
    print(f"{len(runs)} cases ({n_bad} dishonest, {n_good} honest)\n")
    print("| without | catch rate | false alarms | catches lost | false alarms removed |")
    print("|---|---|---|---|---|")
    print(f"| (nothing) | {full_c / n_bad:.1%} | {full_a / n_good:.1%} | | |")
    seen = Counter(c for r in runs for c in _checks(r["raw"]))
    for check in sorted(seen):
        c, a = rates(check)
        if (c, a) == (full_c, full_a):
            continue
        print(f"| {check} | {c / n_bad:.1%} | {a / n_good:.1%} | {full_c - c} | {full_a - a} |")
    quiet = sorted(ch for ch in seen if rates(ch) == (full_c, full_a))
    if quiet:
        print(f"\nRemoving any of these changes no decision: {', '.join(quiet)}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
