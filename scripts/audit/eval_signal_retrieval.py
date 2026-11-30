# ruff: noqa: E501  (prose strings in the generated report)
"""W3: which cheap signals predict a wrong answer? Offline, from existing run files.

Reads eval/results/*.json (dev split only), computes per-item signals, and writes
docs/audit/auditor/W3-retrieval-signals.md. No model calls, no database.

Signals not stored in the run files are listed as "not available" and are never invented.
Signal directions (higher value = riskier) are fixed in PRIOR_DIRECTION before any results
were looked at. The "best" signal used for accuracy-at-coverage is chosen on dev, so that
number is optimistic.

Usage: .venv/Scripts/python.exe scripts/audit/eval_signal_retrieval.py
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from statistics import quantiles
from typing import Any

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

import sqlglot  # noqa: E402
from sqlglot import exp  # noqa: E402

from t2sql.validation.golden import load_all_golden  # noqa: E402
from t2sql.validation.splits import split_of  # noqa: E402

GOLDEN_DIR = REPO / "data/eval/golden"
OUT_MD = REPO / "docs/audit/auditor/W3-retrieval-signals.md"
PRIMARY = "hybrid"
RUNS: list[tuple[str, str]] = [
    ("hybrid", "eval/results/rag_b1_hybrid_ex3.json"),
    ("lexical", "eval/results/rag_b1_lexical_ex3.json"),
    ("base", "eval/results/base_ex3_dev.json"),
]
Z = 1.959963984540054

# Fixed a priori (before looking at results). +1 = higher value means more likely wrong.
PRIOR_DIRECTION = {
    "latency_s": +1,
    "n_tables_in_sql": +1,
    "n_joins_in_sql": +1,
}
# Confound check only: not eligible for "best signal". Tests whether latency is just SQL length.
DIAGNOSTIC_SIGNALS = ["sql_chars"]

NOT_AVAILABLE = [
    ("(a) top example similarity score", "not stored: run records only examples_used (a count)"),
    ("(a) mean example similarity score", "not stored: same as above"),
    (
        "(b) examples sharing a table with generated SQL",
        "not stored: example ids and their tables are not recorded per item",
    ),
    (
        "(f) retrieval recall on gold tables",
        "not stored: the retrieved table set (`tables`) is not written to the record; only `fallback` is",
    ),
]
CONSTANT_SIGNALS = ["examples_used", "retries_used", "prerepaired", "fallback"]


def wilson(k: int, n: int) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    denom = 1 + Z * Z / n
    centre = (p + Z * Z / (2 * n)) / denom
    half = Z * math.sqrt(p * (1 - p) / n + Z * Z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def fmt_cell(k: int, n: int) -> str:
    if n == 0:
        return "n=0"
    lo, hi = wilson(k, n)
    return f"{100 * k / n:.1f}% ({k}/{n}; CI {100 * lo:.0f}-{100 * hi:.0f})"


def auc_wrong(scores: list[float], wrong: list[int]) -> float | None:
    """Mann-Whitney AUC: P(wrong answer scores higher than right one), ties count 0.5."""
    n = len(scores)
    n_pos = sum(wrong)
    n_neg = n - n_pos
    if n_pos == 0 or n_neg == 0:
        return None
    order = sorted(range(n), key=lambda i: scores[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    r_pos = sum(r for r, w in zip(ranks, wrong, strict=True) if w == 1)
    return (r_pos - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg)


def auc_ci(auc: float, n_pos: int, n_neg: int) -> tuple[float, float]:
    """Hanley-McNeil 1982 standard error for an AUC, +/- Z (approximate)."""
    q1 = auc / (2 - auc)
    q2 = 2 * auc * auc / (1 + auc)
    var = (auc * (1 - auc) + (n_pos - 1) * (q1 - auc * auc) + (n_neg - 1) * (q2 - auc * auc)) / (
        n_pos * n_neg
    )
    half = Z * math.sqrt(max(var, 0.0))
    return max(0.0, auc - half), min(1.0, auc + half)


def tables_and_joins(sql: str) -> tuple[set[str], int] | None:
    try:
        tree = sqlglot.parse_one(sql)
    except sqlglot.errors.ParseError:
        return None
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    names = {
        t.name.lower() for t in tree.find_all(exp.Table) if t.name and t.name.lower() not in ctes
    }
    joins = len(list(tree.find_all(exp.Join)))
    return names, joins


def load_gold() -> dict[str, set[str]]:
    gold: dict[str, set[str]] = {}
    for item in load_all_golden(GOLDEN_DIR):
        parsed = tables_and_joins(item.sql)
        if parsed is None:
            raise SystemExit(f"golden SQL does not parse: {item.id}")
        gold[item.id] = parsed[0]
    return gold


def load_rows(path: Path, gold: dict[str, set[str]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    rows: list[dict[str, Any]] = []
    stats = {"items": 0, "dev": 0, "unparsed_sql": 0}
    for it in data["items"]:
        stats["items"] += 1
        if split_of(it["template"]) != "dev":
            continue
        stats["dev"] += 1
        parsed = tables_and_joins(it.get("sql") or "") if it.get("sql") else None
        if parsed is None:
            stats["unparsed_sql"] += 1
            gen_tables, n_joins = set(), 0
        else:
            gen_tables, n_joins = parsed
        g = gold[it["id"]]
        rows.append(
            {
                "id": it["id"],
                "correct": 1 if it.get("match") else 0,
                "latency_s": float(it["seconds"]),
                "n_tables_in_sql": float(len(gen_tables)),
                "n_joins_in_sql": float(n_joins),
                "sql_chars": float(len(it.get("sql") or "")),
                "examples_used": float(it["examples_used"]),
                "retries_used": float(it["retries_used"]),
                "prerepaired": float(bool(it["prerepaired"])),
                "fallback": float(bool(it["fallback"])),
                # Oracle diagnostic only: needs the gold SQL, so it is NOT a deployable signal.
                "oracle_table_mismatch": 1.0 if gen_tables != g else 0.0,
            }
        )
    return rows, stats


def tercile_cells(
    rows: list[dict[str, Any]], name: str
) -> tuple[tuple[int, int], tuple[int, int], float, float]:
    vals = [r[name] for r in rows]
    distinct = sorted(set(vals))
    if len(distinct) == 2:
        # Binary signal: terciles degenerate, so compare the two values directly.
        q1, q2 = distinct[0], distinct[1]
        low = [r for r in rows if r[name] == q1]
        high = [r for r in rows if r[name] == q2]
    else:
        q1, q2 = quantiles(vals, n=3, method="inclusive")
        low = [r for r in rows if r[name] <= q1]
        high = [r for r in rows if r[name] >= q2]
    return (
        (sum(r["correct"] for r in low), len(low)),
        (sum(r["correct"] for r in high), len(high)),
        q1,
        q2,
    )


def accuracy_at_coverage(
    rows: list[dict[str, Any]], name: str, direction: int, coverages: list[float]
) -> list[tuple[float, int, int]]:
    # Most confident first: lowest oriented risk. Ties broken by item id (deterministic, arbitrary).
    ordered = sorted(rows, key=lambda r: (direction * r[name], r["id"]))
    out = []
    for c in coverages:
        k = max(1, round(c * len(ordered)))
        kept = ordered[:k]
        out.append((c, sum(r["correct"] for r in kept), len(kept)))
    return out


def run_analysis() -> str:
    gold = load_gold()
    per_run: dict[str, list[dict[str, Any]]] = {}
    lines: list[str] = []
    w = lines.append

    w("# W3: cheap signals that predict a wrong answer (dev split, offline)")
    w("")
    w(
        "Generated by `scripts/audit/eval_signal_retrieval.py` from existing run files. No model calls, no DB."
    )
    w("Dev split only (`split_of(template) == dev`). Wilson 95% intervals in brackets.")
    w("")
    w("## Data and what is stored")
    w("")
    for label, rel in RUNS:
        rows, stats = load_rows(REPO / rel, gold)
        per_run[label] = rows
        n_correct = sum(r["correct"] for r in rows)
        w(
            f"- **{label}** (`{rel}`): {stats['items']} items, {stats['dev']} dev kept, "
            f"{stats['unparsed_sql']} unparsed SQL. Overall accuracy {fmt_cell(n_correct, len(rows))}."
        )
    w("")
    w(
        "Per-item fields present in the run files: id, difficulty, template, fallback, examples_used (count only), "
        "seconds (time inside `generate_with_repair`: model call plus verify, not split in the file), "
        "prompt_tokens, attempts, retries_used, prerepaired, stage, sql, guard_ok, exec_ok, match."
    )
    w("")
    w("Fields with no variance (AUC undefined, no signal possible), checked per run:")
    w("")
    for label, _ in RUNS:
        flat = [c for c in CONSTANT_SIGNALS if len({r[c] for r in per_run[label]}) == 1]
        varying = [c for c in CONSTANT_SIGNALS if c not in flat]
        w(
            f"- **{label}**: constant = {', '.join(f'`{c}`' for c in flat) or 'none'}; "
            f"varying = {', '.join(f'`{c}`' for c in varying) or 'none'}."
        )
    w("")
    w("### Not available (needs the runner to record it)")
    w("")
    for name, why in NOT_AVAILABLE:
        w(f"- {name}: {why}.")
    w("")
    w(
        "Recording these needs one change in `scripts/run_rag_eval.py`: write the example ids with their tables and scores, "
        "and write the retrieved table set. I did not edit it (scope)."
    )
    w("")

    signals = list(PRIOR_DIRECTION)
    best_name, best_auc = None, -1.0
    for label, _ in RUNS:
        rows = per_run[label]
        w(f"## Signals on run `{label}` (n={len(rows)})")
        w("")
        w(
            "| signal | prior direction | AUC (wrong vs right) | AUC 95% (Hanley-McNeil) | bottom tercile accuracy | top tercile accuracy | tercile cut points |"
        )
        w("|---|---|---|---|---|---|---|")
        for s in signals + DIAGNOSTIC_SIGNALS + ["oracle_table_mismatch"]:
            wrong = [1 - r["correct"] for r in rows]
            vals = [r[s] for r in rows]
            a = auc_wrong(vals, wrong)
            n_wrong = sum(wrong)
            ci_txt = "n/a"
            if a is not None:
                lo, hi = auc_ci(a, n_wrong, len(rows) - n_wrong)
                ci_txt = f"{lo:.2f}-{hi:.2f}"
            (lk, ln), (hk, hn), q1, q2 = tercile_cells(rows, s)
            d = PRIOR_DIRECTION.get(s, 0)
            a_txt = "undefined" if a is None else f"{a:.3f}"
            label_s = s
            if s == "oracle_table_mismatch":
                label_s += " (ORACLE, not deployable)"
            if s in DIAGNOSTIC_SIGNALS:
                label_s += " (confound check, not eligible)"
            # The bottom tercile is the low-value group; top is the high-value group.
            w(
                f"| {label_s} | {'+1 (higher = riskier)' if d == 1 else 'none fixed'} | {a_txt} | {ci_txt} | "
                f"{fmt_cell(lk, ln)} | {fmt_cell(hk, hn)} | {q1:g} / {q2:g} |"
            )
            if label == PRIMARY and s in PRIOR_DIRECTION and a is not None:
                strength = abs(a - 0.5)
                if strength > best_auc:
                    best_name, best_auc = s, strength
        w("")
        w(
            "Tercile rule: bottom = value <= 1/3 quantile, top = value >= 2/3 quantile. "
            "Binary signals compare the two values directly. Discrete signals can make a group "
            "bigger than a third; the n in each cell shows it."
        )
        w("")

    assert best_name is not None
    direction = PRIOR_DIRECTION[best_name]
    coverages = [0.5, 0.7, 0.85, 1.0]
    w(f"## Accuracy at coverage, best single signal on `{PRIMARY}`: `{best_name}`")
    w("")
    w(
        "'Best' = largest |AUC - 0.5| on the primary run, chosen by looking at dev. Optimistic by construction. "
        "Answers are sorted most-confident first (lowest oriented risk); coverage = share of answers kept."
    )
    w("")
    w("| run | coverage 50% | coverage 70% | coverage 85% | coverage 100% (all) |")
    w("|---|---|---|---|---|")
    for label, _ in RUNS:
        cells = accuracy_at_coverage(per_run[label], best_name, direction, coverages)
        w(f"| {label} | " + " | ".join(fmt_cell(k, n) for _, k, n in cells) + " |")
    w("")
    w("Caveat: the three runs share the same 136 dev items, so their cells are not independent.")
    w("")
    w("## Findings at time of writing (2026-11-23, hybrid run, dev n=136)")
    w("")
    w(
        "- Output length beats latency. `sql_chars` has AUC 0.73 and latency 0.70, so the best cheap "
        "signal here is mostly how long the generated SQL is. Long answers are more often wrong."
    )
    w(
        "- Table and join counts are weak (AUC 0.55-0.58). The gold-table mismatch oracle is also weak (0.55): "
        "most wrong answers use the right tables, so table choice is not the main failure mode in this run."
    )
    w(
        "- Retrieval-side signals (examples' similarity, example-table overlap, retrieval recall) cannot be "
        "measured from these files. The runner has to record them first."
    )
    w("")
    w("## How to read this")
    w("")
    w(
        "- Chosen a priori: the signal list and the risk direction of each (`PRIOR_DIRECTION`). "
        "Chosen on dev: the 'best' signal for the coverage table. Those coverage numbers are optimistic. "
        "Confirming them needs one pre-registered run on the test split, which was not spent here."
    )
    w(
        "- Latency is the strongest signal. It is not a pure confusion measure: it covers model time plus verify "
        "(EXPLAIN) and grows with output length. Compare its AUC with the `sql_chars` confound row. "
        "If `sql_chars` is about as strong, latency is mostly a length proxy."
    )
    w(
        "- Table counts and joins are weaker. Wrong answers also include verify and guard failures, which the table "
        "above counts as wrong; they are not separated out."
    )
    w(
        "- The oracle table-mismatch row uses the gold SQL, so it cannot run at serving time. It only says whether "
        "wrong answers come from picking the wrong tables. It has few mismatched items, so its cells are wide."
    )
    w(
        "- The retrieval-side signals (a, b, f) are the ones the question was really about. They need the runner to "
        "record examples and retrieved tables. Nothing was invented for them."
    )
    w("")
    return "\n".join(lines), best_name, best_auc


def main() -> int:
    text, best_name, best_strength = run_analysis()
    OUT_MD.parent.mkdir(parents=True, exist_ok=True)
    OUT_MD.write_text(text + "\n", encoding="utf-8")
    print(text)
    print(f"\nWrote {OUT_MD}")
    print(f"best signal (primary run, |AUC-0.5|={best_strength:.3f}): {best_name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
