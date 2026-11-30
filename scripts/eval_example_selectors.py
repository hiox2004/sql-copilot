"""OFFLINE proxy for few-shot example selectors. Does NOT measure model accuracy.

For each golden DEV item (split_of == 'dev'), retrieve tables as run_baseline does, run every
selector on each store file, and check whether the chosen examples look like the golden SQL:
  cover     some example's tables contain all gold tables
  joins     some example has the same number of joins as the gold SQL
  skeleton  some example has the same SQL skeleton (literals replaced)
  distinct  mean number of distinct patterns among the selected examples
Golden twins are removed first: a store record whose SQL is > 0.9 similar (difflib, normalised)
to the item, or whose template is a golden template id, is never offered for that item.

Usage (database up):
    python scripts/eval_example_selectors.py
    python scripts/eval_example_selectors.py --store data/training/pool_b1.jsonl
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path

import psycopg

from t2sql.core.config import REPO_ROOT, Settings
from t2sql.core.profile import load_profile
from t2sql.dialects import get_dialect
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.retrieval.examples_v2 import (
    SELECTORS,
    load_store,
    normalise_sql,
    select_examples,
    sql_shape,
)
from t2sql.retrieval.retrieve import select_tables_with_reason
from t2sql.validation.golden import load_all_golden
from t2sql.validation.splits import split_of
from t2sql.validation.verify import tables_in_sql

DEFAULT_STORES = [REPO_ROOT / "data" / "training" / "train.jsonl"]
OPTIONAL_STORES = [
    REPO_ROOT / "data" / "training" / "pool_b1.jsonl",
    REPO_ROOT / "data" / "training" / "examples_b1.jsonl",
]
TWIN_RATIO = 0.9
KS = (1, 2, 3)


def _is_twin(sql_a: str, sql_b: str) -> bool:
    a, b = normalise_sql(sql_a), normalise_sql(sql_b)
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    # quick upper bounds first: most pairs cannot reach the threshold
    if matcher.real_quick_ratio() <= TWIN_RATIO or matcher.quick_ratio() <= TWIN_RATIO:
        return False
    return matcher.ratio() > TWIN_RATIO


def _store_paths(extra: list[Path] | None) -> list[Path]:
    if extra:
        return extra
    paths = list(DEFAULT_STORES)
    paths += [p for p in OPTIONAL_STORES if p.exists()]
    return paths


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--store", type=Path, action="append", help="store file (repeatable)")
    args = parser.parse_args()

    settings = Settings.from_env()
    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    dialect = get_dialect(profile.dialect)
    known = set(dictionary.tables)

    golden = load_all_golden(REPO_ROOT / "data" / "eval" / "golden")
    golden_templates = {g.template for g in golden}
    dev = [g for g in golden if split_of(g.template) == "dev"]
    print(f"golden items: {len(golden)}, dev items scored: {len(dev)}")

    stores = {}
    for path in args.store or _store_paths(None):
        recs = [r for r in load_store(path) if r.get("template") not in golden_templates]
        stores[path.name] = recs

    gold_info = {}
    with psycopg.connect(settings.ro_dsn) as conn:
        schema = dialect.introspect(conn, profile.schema_name)
        for item in dev:
            picked, _fallback = select_tables_with_reason(item.question, schema, dictionary)
            gold_tables = tables_in_sql(item.sql, dialect.sqlglot_name, known)
            gold_shape = sql_shape(item.sql)
            gold_info[item.id] = {
                "question": item.question,
                "sql": item.sql,
                "picked": list(picked),
                "gold_tables": {t.lower() for t in gold_tables},
                "joins": gold_shape.joins,
                "skeleton": gold_shape.skeleton,
            }

    # Twins are removed per item, once per store, before any selector runs.
    twin_items: dict[str, int] = {}
    twin_drops: dict[str, int] = {}
    visible: dict[tuple[str, str], list[dict]] = {}
    for store_name, recs in stores.items():
        twin_items[store_name] = 0
        twin_drops[store_name] = 0
        for item_id, info in gold_info.items():
            kept = []
            for r in recs:
                if normalise_sql(r["question"]) == normalise_sql(info["question"]) or _is_twin(
                    r["sql"], info["sql"]
                ):
                    twin_drops[store_name] += 1
                    continue
                kept.append(r)
            if len(kept) < len(recs):
                twin_items[store_name] += 1
            visible[(store_name, item_id)] = kept

    # selector x store x K
    tally: dict[tuple[str, str, int], dict[str, float]] = defaultdict(
        lambda: {"n": 0, "cover": 0, "joins": 0, "skeleton": 0, "distinct": 0.0}
    )
    for store_name in stores:
        for item_id, info in gold_info.items():
            pool = visible[(store_name, item_id)]
            for name in SELECTORS:
                for k in KS:
                    chosen = select_examples(name, pool, info["question"], info["picked"], k)
                    shapes = [sql_shape(r["sql"]) for r in chosen]
                    row = tally[(name, store_name, k)]
                    row["n"] += 1
                    row["cover"] += any(
                        info["gold_tables"] <= {t.lower() for t in r.get("tables") or ()}
                        for r in chosen
                    )
                    row["joins"] += any(s.joins == info["joins"] for s in shapes)
                    row["skeleton"] += any(
                        s.skeleton is not None and s.skeleton == info["skeleton"] for s in shapes
                    )
                    row["distinct"] += len({r.get("pattern") for r in chosen}) if chosen else 0

    print()
    print(
        f"{'selector':<9}{'store':<18}{'K':>2}{'cover%':>8}{'joins%':>8}{'skel%':>8}{'distinct':>10}"
    )
    for name in SELECTORS:
        for store_name in stores:
            for k in KS:
                row = tally[(name, store_name, k)]
                n = row["n"] or 1
                print(
                    f"{name:<9}{store_name:<18}{k:>2}"
                    f"{100 * row['cover'] / n:>8.1f}{100 * row['joins'] / n:>8.1f}"
                    f"{100 * row['skeleton'] / n:>8.1f}{row['distinct'] / n:>10.2f}"
                )
    print()
    for store_name, recs in stores.items():
        print(
            f"{store_name}: {len(recs)} records after golden-template filter; "
            f"items with a twin: {twin_items[store_name]}/{len(gold_info)}; "
            f"twin rows dropped (all items): {twin_drops[store_name]}"
        )
    print("OFFLINE proxy only: it does not measure model accuracy.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
