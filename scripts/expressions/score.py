"""Score py_aep against After Effects on a run of `expr_probe.jsx`.

Prints, for each expression engine, how many cases py_aep evaluates as AE
did, and the others. With `--against`, also lists the cases where AE's
result differs from another run, of an older AE version say.

With `--all`, scores every set of `SETS` under a folder of runs, one line per
set and engine. `--write` saves the failing cases, `--baseline` lists the
cases that fail now and did not in such a file, and the ones that pass now,
and exits 1 when one newly fails.

Usage:
    uv run python scripts/expressions/score.py <run dir> [--against <run dir>]
    uv run python scripts/expressions/score.py --all <truth dir> [--write <file>] [--baseline <file>]
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import TYPE_CHECKING

import py_aep
from py_aep.expressions import host, profile_for
from py_aep.expressions.engine import get_engine
from py_aep.expressions.ops import ExprError

if TYPE_CHECKING:
    from py_aep.expressions.engine import NodeEngine
    from py_aep.models.items.composition import CompItem
    from py_aep.models.properties.property import Property

TOL = 1e-9

# The runs under a truth folder, and how `build_test_truth.py` cuts each.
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
    "ae_truth_p19": None,
    "ae_truth_p19_ae2022": None,
    "ae_truth_p19k": None,
    "ae_truth_p19l": None,
    "ae_truth_p19m": None,
    "ae_truth_r1": "members",
    "ae_truth_r2": "members",
    "ae_truth_r3": "members",
    "ae_truth_p23": "times",
    "ae_truth_p23b": "times",
    "ae_truth_p24": "times",
    "ae_truth_r4": "members",
    "ae_truth_r5": "members",
    "ae_truth_r6": "members",
}


def _decode(value: object) -> object:
    # A double is written as "#<sign><hi>:<lo>:<e>", the 53-bit mantissa
    # hi * 2^27 + lo times 2^e.
    if isinstance(value, str) and value.startswith("#"):
        body = value[1:]
        sign = -1.0 if body.startswith("-") else 1.0
        hi, lo, e = body.lstrip("-").split(":")
        return sign * math.ldexp(int(hi) * 134217728 + int(lo), int(e))
    if isinstance(value, list):
        return [_decode(v) for v in value]
    if isinstance(value, dict):
        return {k: _decode(v) for k, v in value.items()}
    return value


def read_run(run_dir: Path, tag: str) -> dict | None:
    """The run of one engine (`js` or `es`), its cases as replayable records."""
    path = run_dir / f"expr_probe_{tag}.json"
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as f:
        data = _decode(json.load(f))
    profile = profile_for(int(data["ae"].split(".")[0]))
    cases = []
    for case in data["cases"]:
        # AE could not set the expression.
        if "setError" in case:
            continue
        record = {
            "name": case["name"],
            "engine": data["engine"],
            "profile": profile,
            "expr": case["expr"],
            "comp": case.get("comp", "M"),
            "layer": case["layer"],
            "path": case["path"],
            "times": list(case.get("times") or data["times"]),
            "post": list(case["post"]),
        }
        # AE sometimes shows the error only once the evaluation is over.
        if case.get("expressionError") or case.get("expressionErrorAfter"):
            record["error"] = True
        cases.append(record)
    return {"ae": data["ae"], "cases": cases}


def read_comps(path: Path) -> dict[str, CompItem]:
    return {comp.name: comp for comp in py_aep.parse(path).project.compositions}


def _strip(value: object) -> object:
    # A text result is stored with an "S:" prefix.
    if isinstance(value, str) and value.startswith("S:"):
        return value[2:]
    return value


def same(a: object, b: object) -> bool:
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


def _close(a: object, b: object) -> bool:
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_close(x, y) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= TOL * max(1.0, abs(b))
    return a == b


def _resolve(comp: CompItem, case: dict) -> Property:
    node = comp.layer(name=case["layer"])
    for key in case["path"]:
        node = node[key] if isinstance(key, str) else node[int(key) - 1]
    return node  # ty: ignore[invalid-return-type]


def verdict(
    engine: NodeEngine, comps: dict[str, CompItem], case: dict
) -> tuple[str, str]:
    """`exact`, `approx`, `fail` or `missing`, and how py_aep departs from AE."""
    try:
        prop = _resolve(comps[case["comp"]], case)
    except (KeyError, IndexError, ValueError, TypeError) as e:
        return "missing", repr(e)
    prop.expression = case["expr"]
    approx = False
    try:
        for i, time in enumerate(case["times"]):
            want = _strip(case["post"][i])
            try:
                got = host.evaluate_property(
                    engine, prop, time, case["engine"], case["expr"], case["profile"]
                )
            except ExprError as e:
                if case.get("error"):
                    continue
                return "fail", f"t={time} error {e}, AE {want!r}"
            except Exception as e:  # a py_aep bug fails the case
                return "fail", f"t={time} {e!r}"
            if case.get("error"):
                # AE reports the error of one evaluation, a time where the
                # expression yields a value still shows it. Once an error
                # occurred, `preAll` reads as the result too, so it cannot
                # tell the two apart.
                if same(got, want):
                    continue
                if _close(got, want):
                    approx = True
                    continue
                return "fail", f"t={time} {got!r}, AE failed"
            if same(got, want):
                continue
            if _close(got, want):
                approx = True
                continue
            return "fail", f"t={time} {got!r}, AE {want!r}"
    finally:
        prop.expression = ""
    return ("approx" if approx else "exact"), ""


def changed(new: dict, old: dict) -> list[str]:
    """The cases whose AE result differs between two runs."""
    before = {case["name"]: case for case in old["cases"]}
    lines = []
    for case in new["cases"]:
        prior = before.get(case["name"])
        if prior is None:
            lines.append(f"{case['name']} {case['expr']!r} is new")
        elif prior.get("error") != case.get("error") or not same(
            prior["post"], case["post"]
        ):
            lines.append(
                f"{case['name']} {case['expr']!r} gave {prior['post']!r}, "
                f"now {case['post']!r}"
            )
    return lines


def failures(engine: NodeEngine, run_dir: Path, tag: str) -> tuple[dict, list]:
    """The run of one engine and its cases py_aep does not evaluate as AE
    did, each `(case, problem)`."""
    run = read_run(run_dir, tag)
    if run is None:
        return {}, []
    comps = read_comps(run_dir / f"expr_probe_{tag}.aep")
    off = []
    for case in run["cases"]:
        result, problem = verdict(engine, comps, case)
        if result not in ("exact", "approx"):
            off.append((case, problem))
    return run, off


def score_all(engine: NodeEngine, truth_dir: Path) -> dict[str, str]:
    """The failing cases of every set, `set engine name` to the problem."""
    failing = {}
    for set_dir in SETS:
        for tag in ("js", "es"):
            run, off = failures(engine, truth_dir / set_dir, tag)
            if not run:
                continue
            total = len(run["cases"])
            print(f"{set_dir:28} {tag} {total - len(off):6}/{total}", flush=True)
            for case, problem in off:
                failing[f"{set_dir} {tag} {case['name']}"] = (
                    f"{case['expr'][:160]!r} {problem}".replace("\n", " ")
                )
    return failing


def read_failures(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, _, problem = line.partition("\t")
        out[key] = problem
    return out


def compare(failing: dict[str, str], baseline: dict[str, str]) -> int:
    """Print what changed since `baseline`, 1 when a case newly fails."""
    new = [key for key in failing if key not in baseline]
    fixed = [key for key in baseline if key not in failing]
    print(f"{len(failing)} failing, {len(new)} newly failing, {len(fixed)} now passing")
    for key in new:
        print(f"  + {key} {failing[key]}")
    for key in fixed:
        print(f"  - {key}")
    return 1 if new else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--against", type=Path)
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--write", type=Path)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    engine = get_engine()
    if engine is None:
        raise SystemExit("needs Node 22.13 or later")
    if args.all:
        failing = score_all(engine, args.run_dir)
        if args.write:
            lines = [f"{key}\t{problem}" for key, problem in failing.items()]
            args.write.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if args.baseline:
            return compare(failing, read_failures(args.baseline))
        print(f"{len(failing)} failing")
        return 0
    for tag in ("js", "es"):
        run, off = failures(engine, args.run_dir, tag)
        if not run:
            continue
        total = len(run["cases"])
        print(f"{tag} AE {run['ae']} {total - len(off)}/{total}")
        for case, problem in off:
            print(f"    {case['name']} {case['expr']!r} {problem}")
        old = read_run(args.against, tag) if args.against else None
        if old is not None:
            lines = changed(run, old)
            print(f"{tag} {len(lines)} changed since AE {old['ae']}")
            for line in lines:
                print(f"    {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
