"""Paired comparison of two run_baseline.py result files, matched by item id.

Usage:
    python scripts/compare_runs.py A.json B.json [--split dev|test|all]

Only items present in both files are compared (the intersection); dropped items are reported.
Net gain is B over A (c - b). Verdict is 'noise' unless p < 0.05 AND the 95% CI excludes 0.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from freeze_eval import code_mismatch

from t2sql.core.paired_stats import (
    FAILURE_CLASSES,
    failure_class,
    flip_counts,
    paired_compare,
    percentile,
)
from t2sql.validation.splits import split_of

MIN_ITEMS = 100


def load_run(path: Path) -> tuple[dict, dict[str, dict]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data.get("summary", {}), {r["id"]: r for r in data["items"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run_a")
    parser.add_argument("run_b")
    parser.add_argument("--split", choices=["dev", "test", "all"], default="all")
    args = parser.parse_args()

    path_a, path_b = Path(args.run_a), Path(args.run_b)
    summary_a, items_a = load_run(path_a)
    summary_b, items_b = load_run(path_b)

    def keep(item: dict) -> bool:
        return args.split == "all" or split_of(item["template"]) == args.split

    only_a = {i for i, r in items_a.items() if keep(r) and i not in items_b}
    only_b = {i for i, r in items_b.items() if keep(r) and i not in items_a}
    shared = sorted(i for i, r in items_a.items() if keep(r) and i in items_b)
    if not shared:
        raise SystemExit("no shared items to compare")

    rows_a = [items_a[i] for i in shared]
    rows_b = [items_b[i] for i in shared]
    res = paired_compare(
        [bool(r.get("match")) for r in rows_a], [bool(r.get("match")) for r in rows_b]
    )

    print(f"A: {path_a.name}   label={summary_a.get('label', '?')}")
    print(f"B: {path_b.name}   label={summary_b.get('label', '?')}")
    print(f"split={args.split}  n={res.n} (shared items)")
    code_issues = code_mismatch(
        summary_a.get("matrix", {}).get("code"),
        summary_b.get("matrix", {}).get("code"),
        "A",
        "B",
    )
    if code_issues:
        print("!" * 78)
        print("WARNING: RUNS WERE PRODUCED BY DIFFERENT CODE. DO NOT TRUST THIS DELTA.")
        for issue in code_issues:
            print(f"!  {issue}")
        print("!" * 78)
    if only_a or only_b:
        print(
            f"WARNING: item sets differ. Dropped {len(only_a)} item(s) only in A and "
            f"{len(only_b)} only in B; compared the intersection only."
        )
    if res.n < MIN_ITEMS:
        print(f"WARNING: n={res.n} < {MIN_ITEMS}; a gap of a few items is noise at this size.")
    print()
    print(
        f"accuracy A: {100 * res.acc_a:.1f}%   B: {100 * res.acc_b:.1f}%   "
        f"diff (B-A): {100 * (res.acc_b - res.acc_a):+.1f} pts"
    )
    print(f"discordant: b (A right, B wrong) = {res.b}   c (A wrong, B right) = {res.c}")
    print(f"net gain of B over A: {res.net_gain:+d} items")
    print(f"exact McNemar two-sided p = {res.p_value:.4f}")
    print(
        f"paired bootstrap 95% CI of diff (10k, seed fixed): "
        f"[{100 * res.ci_low:+.1f}, {100 * res.ci_high:+.1f}] pts"
    )
    print(f"VERDICT: {res.verdict}")

    for label, rows in (("A", rows_a), ("B", rows_b)):
        stages = Counter(r.get("stage", "?") for r in rows)
        print(
            f"stages {label} (shared items): "
            + ", ".join(f"{k}={v}" for k, v in sorted(stages.items()))
        )
        # Counted on the shared items; the file-level summary count can cover more items.
        print(f"prerepaired {label} (shared items): {sum(1 for r in rows if r.get('prerepaired'))}")

    print_failure_classes(rows_a, rows_b, summary_a, summary_b)


def _latencies(rows: list[dict]) -> list[float]:
    values = []
    for r in rows:
        value = r.get("latency", r.get("seconds"))
        if isinstance(value, int | float):
            values.append(float(value))
    return values


def _json_valid_pct(rows: list[dict]) -> float | None:
    flags = []
    for r in rows:
        if "json_ok" in r:
            flags.append(bool(r["json_ok"]))
        elif "stage" in r:
            flags.append(r["stage"] != "json")
    return 100 * sum(flags) / len(flags) if flags else None


def _latency_text(rows: list[dict], summary: dict) -> str:
    values = _latencies(rows)
    if values:
        return f"p50={percentile(values, 0.5):.2f}s p95={percentile(values, 0.95):.2f}s"
    if "latency_s" in summary:  # older files: per-item latency absent, summary is full-run
        lat = summary["latency_s"]
        return f"p50={lat.get('p50')}s p95={lat.get('p95')}s (summary, full run)"
    return "n/a"


def _json_text(rows: list[dict], summary: dict) -> str:
    pct = _json_valid_pct(rows)
    if pct is not None:
        return f"{pct:.1f}%"
    if "json_valid_pct" in summary:
        return f"{summary['json_valid_pct']}% (summary, full run)"
    return "n/a"


def print_failure_classes(
    rows_a: list[dict], rows_b: list[dict], summary_a: dict, summary_b: dict
) -> None:
    classes_a = [failure_class(r) for r in rows_a]
    classes_b = [failure_class(r) for r in rows_b]
    count_a, count_b = Counter(classes_a), Counter(classes_b)
    shown = [c for c in FAILURE_CLASSES if c != "unknown" or count_a[c] or count_b[c]]
    print()
    print(f"failure classes (shared items, n={len(rows_a)}):")
    print(f"  {'class':<16}{'A':>6}{'B':>6}")
    for cls in shown:
        print(f"  {cls:<16}{count_a[cls]:>6}{count_b[cls]:>6}")
    print("item flips A -> B (class changed):")
    flips = flip_counts(classes_a, classes_b)
    if not flips:
        print("  none")
    for (src, dst), k in flips.most_common():
        print(f"  {src} -> {dst}: {k}")
    print()
    print(f"latency A: {_latency_text(rows_a, summary_a)}   B: {_latency_text(rows_b, summary_b)}")
    print(f"json_valid A: {_json_text(rows_a, summary_a)}   B: {_json_text(rows_b, summary_b)}")


if __name__ == "__main__":
    main()
