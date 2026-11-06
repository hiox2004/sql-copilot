"""Build data/training/train.jsonl from verified template candidates.

Usage:  python -m training.data_gen.build_dataset [--out PATH] [--limit N]
Needs the database running. Prompts come only from t2sql.generation.prompt.build_messages.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from training.data_gen.verify import Verifier, load_golden_references, make_db_executor


def to_record(cand, context: str, today) -> dict:
    from t2sql.generation.prompt import build_messages

    messages = build_messages(cand.question, context, today)
    answer = json.dumps({"sql": cand.sql, "assumptions": []}, ensure_ascii=False)
    return {"messages": [*messages, {"role": "assistant", "content": answer}]}


def stratify(cands: list, max_share: float = 0.15, seed: int = 0) -> list:
    """Cap every pattern at max_share of the result (deterministic sample, original order)."""
    import random

    counts = Counter(c.pattern for c in cands)
    cap = 1
    while cap + 1 <= max_share * sum(min(v, cap + 1) for v in counts.values()):
        cap += 1
    rng = random.Random(seed)
    keep: set[int] = set()
    for pat in sorted(counts):
        idx = [i for i, c in enumerate(cands) if c.pattern == pat]
        keep.update(rng.sample(idx, min(cap, len(idx))))
    return [c for i, c in enumerate(cands) if i in keep]


def write_jsonl(records: list[dict], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main() -> int:
    import psycopg
    from training.data_gen import templates

    from t2sql.core.config import REPO_ROOT, Settings
    from t2sql.core.profile import load_profile
    from t2sql.dialects import get_dialect
    from t2sql.retrieval.context import render_context
    from t2sql.retrieval.dictionary import load_dictionary

    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(REPO_ROOT / "data" / "training" / "train.jsonl"))
    parser.add_argument("--limit", type=int, default=0, help="keep at most N examples (0 = all)")
    args = parser.parse_args()

    settings = Settings.from_env()
    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    dialect = get_dialect(profile.dialect)
    guard_kwargs = {
        "dialect": dialect,
        "allowed_tables": set(dictionary.tables),
        "blocked_columns": dictionary.blocked_columns(),
    }
    shapes, questions = load_golden_references(
        REPO_ROOT / "data" / "eval" / "golden", dialect.sqlglot_name
    )
    with psycopg.connect(settings.ro_dsn) as conn:
        schema = dialect.introspect(conn, profile.schema_name)
        verifier = Verifier(
            make_db_executor(conn, guard_kwargs), shapes, questions, dialect.sqlglot_name
        )
        kept = verifier.filter(templates.generate_all(schema, dictionary, seed=0))
    before = len(kept)
    kept = stratify(kept)
    print(f"stratified {before} -> {len(kept)} (max 15% per pattern)")
    if args.limit:
        kept = kept[: args.limit]
    records = []
    for cand in kept:
        tables = getattr(cand, "tables", None) or None
        context = render_context(schema, dictionary, settings.ref_now, tables)
        records.append(to_record(cand, context, settings.ref_now))
    write_jsonl(records, Path(args.out))

    print(f"wrote {len(records)} examples to {args.out}")
    print("per pattern:", dict(Counter(c.pattern for c in kept)))
    print("rejected:", dict(verifier.rejected))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
