"""Build val_devlike.jsonl: DEV golden items in the training-row format (eval only, never training).

Why: val.jsonl comes from the same generator as train.jsonl, so its loss says nothing about
hand-written SQL (audit 03, 06). val_devlike asks the same question as a training row, but the
answer is a hand-written golden SQL. Its teacher-forced loss tells us whether the adapter fits
that style. It is logged, not used to pick the adapter (see training/qlora_colab.py).

Rules: only items with split_of(template) == "dev" (test items never reach this file). Rows come
from the shared prompt builder (t2sql.generation.prompt.build_messages, via to_record) and the
same context builder as the training rows (_context_builder: same table picking and rendering).
Assistant answer = golden SQL in the JSON answer format with empty assumptions.

UNTESTED on Colab: the file is consumed by qlora_colab.py as eval set "val_devlike".
Usage (repo root, DB up): python -m training.data_gen.devlike_val --arm B1
"""

from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace

from training.data_gen.build_dataset import _context_builder, to_record, write_jsonl

from t2sql.validation.splits import split_of
from t2sql.validation.verify import tables_in_sql

REPO = Path(__file__).resolve().parents[2]
GOLDEN_DIR = REPO / "data" / "eval" / "golden"


def dev_items(items: list) -> list:
    """Only the dev side of the template split (split_of is frozen, so this is stable)."""
    return [i for i in items if split_of(i.template) == "dev"]


def build_devlike(
    items: list, context_for, today, known_tables: list[str], sqlglot_dialect: str
) -> list[dict]:
    """Training-format rows for the dev golden items. Pure: no database access here.

    `context_for(rec)` is the training context builder; rec has question, sql and tables.
    """
    rows = []
    for item in dev_items(items):
        cand = SimpleNamespace(
            question=item.question, sql=item.sql, pattern="golden", template=item.template
        )
        tables = tables_in_sql(item.sql, sqlglot_dialect, known_tables)
        context = context_for({"question": item.question, "sql": item.sql, "tables": tables})
        rows.append(
            to_record(cand, context, today, kind="devlike", tables=tuple(tables), style="golden")
        )
    return rows


def main(argv: list[str] | None = None) -> int:
    from training.data_gen.profile_args import add_profile_argument, load_active_profile

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--arm", required=True, help="arm name, e.g. B1 (names the output folder)")
    add_profile_argument(parser)
    args = parser.parse_args(argv)

    import psycopg

    from t2sql.core.config import REPO_ROOT, Settings
    from t2sql.dialects import get_dialect
    from t2sql.retrieval.bm25 import rank_tables
    from t2sql.retrieval.context import render_context
    from t2sql.retrieval.dictionary import load_dictionary
    from t2sql.validation.golden import load_all_golden

    settings = Settings.from_env()
    active = load_active_profile(args.profile)
    profile = active.profile
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    dialect = get_dialect(profile.dialect)
    with psycopg.connect(settings.ro_dsn) as conn:
        schema = dialect.introspect(conn, profile.schema_name)
    context_for = _context_builder(
        schema, dictionary, active.ref_now, rank_tables, render_context, dialect.sqlglot_name
    )
    known = [t.name for t in schema.tables]
    rows = build_devlike(
        load_all_golden(GOLDEN_DIR), context_for, active.ref_now, known, dialect.sqlglot_name
    )
    out = REPO / "data" / "training" / "arms" / args.arm / "val_devlike.jsonl"
    digest = write_jsonl(rows, out)
    print(f"wrote {len(rows)} dev rows to {out} sha256={digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
