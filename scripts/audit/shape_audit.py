"""Shape audit: compare the SQL shape of training arms (A1/A2/A3) with golden dev/test SQL.

Read-only. Parses every SQL with sqlglot (postgres dialect) and prints markdown tables to stdout.
Run: python scripts/audit/shape_audit.py > <scratch>/shape.md
"""

from __future__ import annotations

import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

import sqlglot  # noqa: E402
from sqlglot import exp  # noqa: E402

from t2sql.validation.golden import load_all_golden  # noqa: E402
from t2sql.validation.splits import split_of  # noqa: E402

DIALECT = "postgres"
ARMS = ["A1", "A2", "A3"]
DATA = ROOT / "data" / "training" / "arms"
GOLDEN = ROOT / "data" / "eval" / "golden"

AGG_KNOWN = {"Count", "Sum", "Avg", "Min", "Max"}
DATE_CLASSES = tuple(
    getattr(exp, n)
    for n in (
        "DateAdd",
        "DateSub",
        "DateDiff",
        "Interval",
        "DateTrunc",
        "TimestampTrunc",
        "Extract",
        "DatetimeTrunc",
        "TimeStrToDate",
        "CurrentDate",
    )
    if hasattr(exp, n)
)
FEATURES = [
    "joins_any",
    "join_1",
    "join_2plus",
    "multi_table",
    "group_by",
    "having",
    "subquery",
    "cte",
    "window",
    "set_op",
    "distinct",
    "agg_any",
    "agg_count",
    "agg_sum_avg",
    "agg_minmax",
    "agg_other",
    "date_arith",
    "case",
    "exists",
    "order_by",
    "limit",
]
BUCKETS = ["single_no_join", "multi_no_join", "join_1", "join_2plus"]


def features(sql: str) -> dict:
    root = sqlglot.parse_one(sql, read=DIALECT)
    ctes = {c.alias_or_name for c in root.find_all(exp.CTE)}
    tables = {t.name for t in root.find_all(exp.Table) if t.name and t.name not in ctes}
    joins = len(list(root.find_all(exp.Join)))
    subq = any(
        s.find_ancestor(exp.Select) is not None and s.find_ancestor(exp.CTE) is None
        for s in root.find_all(exp.Select)
    )
    setop = root.find(exp.Union, exp.Intersect, exp.Except) is not None
    names = {type(a).__name__ for a in root.find_all(exp.AggFunc)}
    f = {
        "tables": tables,
        "n_tables": len(tables),
        "joins": joins,
        "joins_any": joins >= 1,
        "join_1": joins == 1,
        "join_2plus": joins >= 2,
        "multi_table": len(tables) >= 2,
        "group_by": root.find(exp.Group) is not None,
        "having": root.find(exp.Having) is not None,
        "subquery": subq,
        "cte": bool(ctes),
        "window": root.find(exp.Window) is not None,
        "set_op": setop,
        "distinct": root.find(exp.Distinct) is not None,
        "agg_any": bool(names),
        "agg_count": "Count" in names,
        "agg_sum_avg": bool(names & {"Sum", "Avg"}),
        "agg_minmax": bool(names & {"Min", "Max"}),
        "agg_other": bool(names - AGG_KNOWN),
        "date_arith": root.find(*DATE_CLASSES) is not None if DATE_CLASSES else False,
        "case": root.find(exp.Case) is not None,
        "exists": root.find(exp.Exists) is not None,
        "order_by": root.find(exp.Order) is not None,
        "limit": root.find(exp.Limit) is not None,
    }
    if joins == 0 and len(tables) <= 1:
        f["bucket"] = "single_no_join"
    elif joins == 0:
        f["bucket"] = "multi_no_join"
    elif joins == 1:
        f["bucket"] = "join_1"
    else:
        f["bucket"] = "join_2plus"
    f["canon"] = root.sql(dialect=DIALECT)
    return f


def load_arm(arm: str) -> list[dict]:
    rows = []
    for line in (DATA / arm / "train.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        content = json.loads(r["messages"][2]["content"])
        rows.append({"sql": content["sql"], "meta": r["meta"]})
    return rows


def pct(n: int, d: int) -> str:
    return f"{100 * n / d:.1f}%" if d else "n/a"


def main() -> None:
    sets: dict[str, list[dict]] = {}
    parse_fail: Counter = Counter()
    for arm in ARMS:
        out = []
        for r in load_arm(arm):
            try:
                f = features(r["sql"])
            except Exception:  # noqa: BLE001 - count parse failures, do not hide them
                parse_fail[arm] += 1
                continue
            f["pattern"] = r["meta"].get("pattern", "?")
            f["template"] = r["meta"].get("template", "?")
            f["kind"] = r["meta"].get("kind", "?")
            out.append(f)
        sets[arm] = out

    golden = load_all_golden(GOLDEN)
    for split in ("dev", "test"):
        out = []
        for g in (g for g in golden if split_of(g.template) == split):
            f = features(g.sql)
            f["pattern"] = "(golden: no pattern field)"
            f["template"] = g.template
            f["kind"] = "golden"
            f["tags"] = list(g.tags)
            out.append(f)
        sets[f"golden_{split}"] = out

    names = list(sets)
    print("## Parse failures\n")
    print({a: parse_fail[a] for a in ARMS}, "\n")

    print("## Sizes\n")
    print("| set | rows | distinct canon SQL | rows per distinct SQL | templates |")
    print("|---|---|---|---|---|")
    for n in names:
        rs = sets[n]
        d = len({r["canon"] for r in rs})
        t = len({r["template"] for r in rs})
        print(f"| {n} | {len(rs)} | {d} | {len(rs) / d:.2f} | {t} |")
    print()

    print("## Feature share (% of rows)\n")
    print("| feature | " + " | ".join(names) + " |")
    print("|---" * (len(names) + 1) + "|")
    for ft in FEATURES:
        cells = [pct(sum(1 for r in sets[n] if r[ft]), len(sets[n])) for n in names]
        print(f"| {ft} | " + " | ".join(cells) + " |")
    print()

    print("## Shape buckets (% of rows)\n")
    print("| bucket | " + " | ".join(names) + " |")
    print("|---" * (len(names) + 1) + "|")
    for b in BUCKETS:
        cells = []
        for n in names:
            c = sum(1 for r in sets[n] if r["bucket"] == b)
            cells.append(f"{pct(c, len(sets[n]))} ({c})")
        print(f"| {b} | " + " | ".join(cells) + " |")
    print()

    print("## Distinct SQL and rows per distinct SQL by bucket\n")
    print("| set | bucket | rows | distinct SQL | rows/distinct |")
    print("|---|---|---|---|---|")
    for n in names:
        for b in BUCKETS:
            rs = [r for r in sets[n] if r["bucket"] == b]
            d = len({r["canon"] for r in rs})
            ratio = f"{len(rs) / d:.2f}" if d else "n/a"
            print(f"| {n} | {b} | {len(rs)} | {d} | {ratio} |")
    print()

    print("## Pattern distribution (training arms; golden has no pattern field)\n")
    pats = {a: Counter(r["pattern"] for r in sets[a]) for a in ARMS}
    all_pats = sorted(set().union(*[set(c) for c in pats.values()]))
    print("| pattern | " + " | ".join(ARMS) + " |")
    print("|---|---|---|---|")
    for p in all_pats:
        cells = [f"{pct(pats[a][p], len(sets[a]))} ({pats[a][p]})" for a in ARMS]
        print(f"| {p} | " + " | ".join(cells) + " |")
    print()

    print("## Top 15 templates by row count (training arms)\n")
    for a in ARMS:
        tc = Counter(r["template"] for r in sets[a])
        dist: dict[str, set] = defaultdict(set)
        for r in sets[a]:
            dist[r["template"]].add(r["canon"])
        print(f"### {a}\n")
        print("| template | rows | distinct SQL | share |")
        print("|---|---|---|---|")
        for t, c in tc.most_common(15):
            print(f"| {t} | {c} | {len(dist[t])} | {pct(c, len(sets[a]))} |")
        print()

    print("## Table skew (rows whose SQL touches the table)\n")
    print("| set | distinct tables | top table | top share | median rows/table | max/median |")
    print("|---|---|---|---|---|---|")
    table_rows: dict[str, Counter] = {}
    for n in names:
        tc: Counter = Counter()
        for r in sets[n]:
            tc.update(r["tables"])
        table_rows[n] = tc
        top, topc = tc.most_common(1)[0]
        med = statistics.median(tc.values())
        print(
            f"| {n} | {len(tc)} | {top} | {pct(topc, len(sets[n]))} | {med} | "
            f"{max(tc.values()) / med:.1f} |"
        )
    print()

    print("## Golden tables (dev+test) vs training coverage, lowest A3 coverage first\n")
    golden_tables: Counter = Counter()
    for n in ("golden_dev", "golden_test"):
        for r in sets[n]:
            golden_tables.update(r["tables"])
    print("| golden table | golden rows | A1 | A2 | A3 | A3 rows per golden row |")
    print("|---|---|---|---|---|---|")
    order = sorted(golden_tables.items(), key=lambda kv: (table_rows["A3"].get(kv[0], 0), kv[0]))
    for t, gc in order[:12]:
        counts = [table_rows[a].get(t, 0) for a in ARMS]
        print(f"| {t} | {gc} | {counts[0]} | {counts[1]} | {counts[2]} | {counts[2] / gc:.0f} |")
    print()

    print("## Golden tags (top 15, dev+test) for context\n")
    tags: Counter = Counter()
    for n in ("golden_dev", "golden_test"):
        for r in sets[n]:
            tags.update(r["tags"])
    print(", ".join(f"{t} ({c})" for t, c in tags.most_common(15)))
    print()

    # COMPUTED: target mix. Joins 35% (25% one join, 10% two or more); single-table capped at 50%;
    # zero-join multi-table (subquery / EXISTS / set op) 15%. Golden dev+test is the reference.
    target = {"single_no_join": 0.50, "multi_no_join": 0.15, "join_1": 0.25, "join_2plus": 0.10}
    print("## COMPUTED target mix (rows per bucket) per training arm\n")
    print("Target shares: " + ", ".join(f"{b} {v:.0%}" for b, v in target.items()) + "\n")
    print(
        "| arm | N now | bucket | have | target share | target rows at same N "
        "| surplus (drop) | shortfall (generate) |"
    )
    print("|---|---|---|---|---|---|---|---|")
    for a in ARMS:
        n_now = len(sets[a])
        for b in BUCKETS:
            have = sum(1 for r in sets[a] if r["bucket"] == b)
            need = round(target[b] * n_now)
            print(
                f"| {a} | {n_now} | {b} | {have} | {target[b]:.0%} | {need} | "
                f"{max(0, have - need)} | {max(0, need - have)} |"
            )
    print()

    # COMPUTED: how many rows a per-SQL cap would drop, and what join rows exist in total.
    print("## COMPUTED: rows dropped by a cap of K rows per distinct SQL (per arm)\n")
    print("| arm | K=1 | K=2 | K=3 | distinct SQL |")
    print("|---|---|---|---|---|")
    for a in ARMS:
        cnt = Counter(r["canon"] for r in sets[a])
        cells = [sum(max(0, c - k) for c in cnt.values()) for k in (1, 2, 3)]
        print(f"| {a} | {cells[0]} | {cells[1]} | {cells[2]} | {len(cnt)} |")
    print()

    # COMPUTED: single-table templates above a per-template cap.
    print("## COMPUTED: single-table (no join) templates, rows above a cap of 25 per template\n")
    print("| arm | single rows | templates over 25 | rows dropped by cap |")
    print("|---|---|---|---|")
    for a in ARMS:
        tc = Counter(r["template"] for r in sets[a] if r["bucket"] == "single_no_join")
        over = {t: c for t, c in tc.items() if c > 25}
        dropped = sum(c - 25 for c in over.values())
        print(f"| {a} | {sum(tc.values())} | {len(over)} | {dropped} |")
    print()
    print("Top 15 single-table templates (A3):\n")
    tc3 = Counter(r["template"] for r in sets["A3"] if r["bucket"] == "single_no_join")
    print("| template | rows |")
    print("|---|---|")
    for t, c in tc3.most_common(15):
        print(f"| {t} | {c} |")
    print()
    print("Join-bearing templates in A3 (top 15 by join rows):\n")
    tj = Counter(r["template"] for r in sets["A3"] if r["joins"] >= 1)
    print("| template | join rows |")
    print("|---|---|")
    for t, c in tj.most_common(15):
        print(f"| {t} | {c} |")


if __name__ == "__main__":
    main()
