"""Build the expression truth the test suite replays.

Reads the runs of `expr_probe.jsx` under `<truth dir>`, one folder per set
in `SETS`, and writes `tests/data/expression_truth.json.gz`, which
`tests/roundtrip/test_expression_truth.py` replays on
`samples/expressions/probe.aep`.

- The hand-written sets are kept whole, `ae_truth` and `ae_truth_p4` cut to
  three times per case and the fuzz sets to three cases per member.
- No case whose result follows the machine (time zone, locale, installed
  fonts).
- Each case is replayed on its own run's project and on the fixture, and
  kept only when both give the same verdict, as random, wiggle and noise
  seed from layer ids, and py_aep matches AE there. A failure in the test is
  then a regression.

Usage: uv run python scripts/expressions/build_test_truth.py <truth dir>
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
from pathlib import Path

from score import read_comps, read_run, verdict

from py_aep.expressions.engine import get_engine

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "samples" / "expressions" / "probe.aep"
OUT = REPO / "tests" / "data" / "expression_truth.json.gz"

# Set folder, and how to cut it.
SETS = {
    "ae_truth_syntax": None,
    "ae_truth_semantics": None,
    "ae_truth_native_member": None,
    "ae_truth_missing_member": None,
    "ae_truth_missing_member2": None,
    "ae_truth_missing_member3": None,
    "ae_truth_missing_member4": None,
    "ae_truth_legacy_this": None,
    "ae_truth_host_assign": None,
    "ae_truth_host_assign2": None,
    "ae_truth_bare_read/b1": None,
    "ae_truth_bare_read/b2": None,
    "ae_truth_bare_read/b23": None,
    "ae_truth_bare_read/b3": None,
    "ae_truth_bare_read/b5": None,
    "ae_truth_bare_read/b6": None,
    "ae_truth_v8version": None,
    "ae_truth_p18": None,
    "ae_truth_p6": None,
    "ae_truth_p7": None,
    "ae_truth": "times",
    "ae_truth_p4": "times",
    "ae_truth_fuzz": "members",
    "ae_truth_fuzz2": "members",
    "ae_truth_fuzz_smoke": "members",
    "ae_truth_p5": "members",
    "ae_truth_p18_ae2022": None,
    "ae_truth_ver/ae2018": None,
    "ae_truth_ver/ae2022": None,
    "ae_truth_ver/ae2023": None,
    "ae_truth_ver/ae2024": None,
    "ae_truth_ver/ae2025": None,
    "ae_truth_ver/ae2026": None,
}
# Results that follow the machine, time zone and locale (Date, Intl) and the
# installed fonts (a text layer's sourceRectAtTime).
MACHINE = re.compile(r"Date|toLocale|Intl|sourceRectAtTime")
PER_MEMBER = 3
KEY = ("engine", "profile", "expr", "comp", "layer", "path", "times")


def select(cases: list[dict], cut: str | None) -> list[dict]:
    per_member: dict[str, int] = {}
    out = []
    for case in cases:
        if MACHINE.search(case["expr"]):
            continue
        if cut == "times" and len(case["times"]) > 3:
            keep = [0, len(case["times"]) // 2, len(case["times"]) - 1]
            for field in ("times", "post", "pre"):
                if field in case:
                    case[field] = [case[field][i] for i in keep]
        if cut == "members":
            member = re.sub(r"_\d+$", "", case["name"])
            if per_member.get(member, 0) >= PER_MEMBER:
                continue
            per_member[member] = per_member.get(member, 0) + 1
        out.append(case)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("truth_dir", type=Path)
    args = parser.parse_args()
    engine = get_engine()
    if engine is None:
        raise SystemExit("needs Node 22.13 or later")
    shared = read_comps(FIXTURE)
    kept = []
    seen = set()
    for set_dir, cut in SETS.items():
        for tag in ("js", "es"):
            run = read_run(args.truth_dir / set_dir, tag)
            if run is None:
                continue
            own = read_comps(args.truth_dir / set_dir / f"expr_probe_{tag}.aep")
            name = set_dir.replace("ae_truth_", "").replace("ae_truth", "core")
            n_kept = n_bound = n_fail = 0
            for case in select(run["cases"], cut):
                key = json.dumps([case[k] for k in KEY])
                if key in seen:
                    continue
                seen.add(key)
                if case["comp"] not in shared:
                    n_bound += 1
                    continue
                here, _ = verdict(engine, own, case)
                there, _ = verdict(engine, shared, case)
                if here != there:
                    n_bound += 1
                    continue
                if there == "fail":
                    n_fail += 1
                    continue
                record = {"set": name}
                record.update(case)
                if there == "approx":
                    record["approx"] = True
                kept.append(record)
                n_kept += 1
            print(
                f"{set_dir:28} {tag} kept {n_kept:5} fixture-bound {n_bound:4} failing {n_fail:4}"
            )
    body = json.dumps({"fixture": "samples/expressions/probe.aep", "cases": kept})
    # A fixed mtime keeps the file identical from one build to the next.
    with gzip.GzipFile(OUT, "wb", compresslevel=9, mtime=0) as f:
        f.write(body.encode("utf-8"))
    evals = sum(len(case["times"]) for case in kept)
    print(f"{len(kept)} cases, {evals} evaluations, {OUT.stat().st_size:,} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
