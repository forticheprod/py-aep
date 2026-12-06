"""Score py_aep against After Effects on a run of `expr_probe.jsx`.

Prints, for each expression engine, how many cases py_aep evaluates as AE
did, and the others. With `--against`, also lists the cases where AE's
result differs from another run, of an older AE version say.

Usage: uv run python scripts/expressions/score.py <run dir> [--against <run dir>]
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
        if case.get("expressionError"):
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--against", type=Path)
    args = parser.parse_args()
    engine = get_engine()
    if engine is None:
        raise SystemExit("needs Node 22.13 or later")
    for tag in ("js", "es"):
        run = read_run(args.run_dir, tag)
        if run is None:
            continue
        comps = read_comps(args.run_dir / f"expr_probe_{tag}.aep")
        off = []
        for case in run["cases"]:
            result, problem = verdict(engine, comps, case)
            if result not in ("exact", "approx"):
                off.append(f"{case['name']} {case['expr']!r} {problem}")
        total = len(run["cases"])
        print(f"{tag} AE {run['ae']} {total - len(off)}/{total}")
        for line in off:
            print(f"    {line}")
        old = read_run(args.against, tag) if args.against else None
        if old is not None:
            lines = changed(run, old)
            print(f"{tag} {len(lines)} changed since AE {old['ae']}")
            for line in lines:
                print(f"    {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
