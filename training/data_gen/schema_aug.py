"""Schema-side augmentation: the same question and answer, a different way of showing the schema.

Why: a small model can learn to rely on where a table or column sits in the prompt (first table,
first column) instead of reading the names. Shuffling the order and adding distractor tables
removes that shortcut. Only the CONTEXT changes. The question, the answer SQL and the template
key stay the same, so the template split of build_dataset is unaffected.

Rules (kept by construction and checked in tests/unit/test_schema_aug.py):
  * table and column NAMES are never changed; only their order and which tables are shown,
  * every gold table (the tables the answer reads) is always shown,
  * PII columns are never shown: the context is still rendered by the unchanged render_context
    with the ORIGINAL dictionary's blocked columns; we only copy the schema and the dictionary,
  * the context stays under TOKEN_BUDGET (chars / CHARS_PER_TOKEN); distractors are trimmed first,
  * the schema and dictionary passed in are never modified (frozen dataclasses and pydantic
    models are copied with dataclasses.replace and model_copy).

Distractors: BM25 over the table documents (query = the gold tables' own words, plus the question
when given), then the foreign-key neighbours of the gold tables. One "near-miss" distractor is
the non-gold table whose words overlap most with the gold tables (Jaccard), e.g. invoices next to
orders. The overlap is a word-level proxy for "semantically similar", not a learned measure.

Use: `augment_rows` returns NEW rows tagged kind='schema_shuffle'. Callers append them to the
training set. Originals are not touched.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import random
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from t2sql.core.dictionary_models import Dictionary
from t2sql.core.schema_models import SchemaInfo
from t2sql.generation.prompt import build_messages
from t2sql.retrieval.bm25 import bm25_scores, build_table_docs, tokenize
from t2sql.retrieval.context import render_context
from t2sql.retrieval.fk_walk import expand_with_fk

KIND = "schema_shuffle"
TOKEN_BUDGET = 1800
CHARS_PER_TOKEN = 4.1
MIN_EXTRA = 1  # distractors before the near-miss, drawn uniformly
MAX_EXTRA = 4
DESCRIPTION_DROP_SHARE = 0.25  # share of variants that blank one distractor's description
QUESTION_MARKER = "\n\n## Question\n"


def _fits(text: str) -> bool:
    return len(text) / CHARS_PER_TOKEN <= TOKEN_BUDGET


def _check_gold(schema: SchemaInfo, gold: Sequence[str]) -> list[str]:
    known = schema.table_names
    unknown = [g for g in gold if g not in known]
    if unknown:
        raise ValueError(f"gold tables not in schema: {unknown}")
    return list(dict.fromkeys(gold))


def _distractor_order(
    schema: SchemaInfo, dictionary: Dictionary, gold: list[str], question: str | None
) -> tuple[list[str], str | None]:
    """Non-gold tables, best first: BM25 matches, then FK neighbours. Plus the near-miss name."""
    docs = build_table_docs(schema, dictionary)
    gold_docs = [d for d in docs if d.name in gold]
    query = [tok for d in gold_docs for tok in d.tokens]
    if question:
        query += tokenize(question)
    scores = bm25_scores(query, docs)
    ranked = sorted(
        (n for n, s in scores.items() if s > 0 and n not in gold),
        key=lambda n: (-scores[n], n),
    )
    fk = expand_with_fk(list(gold), schema, hops=1, limit=len(schema.tables))
    for name in fk:
        if name not in gold and name not in ranked:
            ranked.append(name)

    # Near-miss: most word overlap with the gold tables (Jaccard), among non-gold tables.
    gold_words = {tok for d in gold_docs for tok in d.tokens}
    best: str | None = None
    best_score = 0.0
    for doc in sorted(docs, key=lambda d: d.name):
        if doc.name in gold:
            continue
        words = set(doc.tokens)
        union = gold_words | words
        score = len(gold_words & words) / len(union) if union else 0.0
        if score > best_score:
            best, best_score = doc.name, score
    return ranked, best


def _shuffled_schema(schema: SchemaInfo, rng: random.Random) -> SchemaInfo:
    """Same tables and columns (same names), new table order and column order per table."""
    tables = list(schema.tables)
    rng.shuffle(tables)
    out = []
    for table in tables:
        cols = list(table.columns)
        rng.shuffle(cols)
        out.append(dataclasses.replace(table, columns=tuple(cols)))
    return dataclasses.replace(schema, tables=tuple(out))


def _render(
    schema: SchemaInfo,
    dictionary: Dictionary,
    ref_now: datetime,
    shown: set[str],
    blank_description: str | None,
    rng: random.Random,
) -> str:
    new_schema = _shuffled_schema(schema, rng)
    new_dict = dictionary
    if blank_description is not None:
        # Keep the entry (so its PII flags stay in blocked_columns); only the description changes.
        entry = dictionary.tables[blank_description]
        tables = dict(dictionary.tables)
        short = f"{blank_description} table"
        tables[blank_description] = entry.model_copy(update={"description": short})
        new_dict = dictionary.model_copy(update={"tables": tables})
    return render_context(new_schema, new_dict, ref_now, tables=shown)


def _variant(
    schema: SchemaInfo,
    dictionary: Dictionary,
    ref_now: datetime,
    gold: list[str],
    seed: int | str,
    index: int,
    order: list[str],
    near: str | None,
) -> tuple[str, list[str]] | None:
    rng = random.Random(f"schema_aug:{seed}:{index}:{'|'.join(sorted(gold))}")
    n_extra = rng.randint(MIN_EXTRA, MAX_EXTRA)
    pool = list(order)
    picked: list[str] = []
    # The best-ranked distractor always comes first; the rest are a seeded sample of the pool.
    if pool:
        picked.append(pool.pop(0))
    while pool and len(picked) < n_extra:
        picked.append(pool.pop(rng.randrange(len(pool))))
    if near and near not in picked:
        picked.append(near)
    blank: str | None = None
    if picked and rng.random() < DESCRIPTION_DROP_SHARE:
        blank = rng.choice(picked)
    # Trim distractors (never gold) until the context fits. The near-miss is trimmed first.
    while True:
        shown = set(gold) | set(picked)
        text = _render(schema, dictionary, ref_now, shown, blank, rng)
        if _fits(text) or not picked:
            break
        victim = near if near in picked else picked[-1]
        picked.remove(victim)
        if blank == victim:
            blank = None
    if not _fits(text):
        return None  # the gold tables alone do not fit: no variant for this query
    return text, sorted(shown)


def _variants(
    schema: SchemaInfo,
    dictionary: Dictionary,
    ref_now: datetime,
    gold: list[str],
    seed: int | str,
    variants: int,
    question: str | None,
) -> list[tuple[str, list[str]]]:
    gold = _check_gold(schema, gold)
    order, near = _distractor_order(schema, dictionary, gold, question)
    out: list[tuple[str, list[str]]] = []
    for i in range(variants):
        made = _variant(schema, dictionary, ref_now, gold, seed, i, order, near)
        if made is not None:
            out.append(made)
    return out


def shuffled_contexts(
    schema: SchemaInfo,
    dictionary: Dictionary,
    ref_now: datetime,
    gold_tables: Sequence[str],
    seed: int | str,
    variants: int = 2,
    question: str | None = None,
) -> list[str]:
    """Up to `variants` context strings for the same gold tables, each different in order and
    distractors. Deterministic for a given seed. Never removes a gold table or renames anything."""
    made = _variants(schema, dictionary, ref_now, list(gold_tables), seed, variants, question)
    return [text for text, _ in made]


@functools.cache
def _default_sqlglot_dialect() -> str:
    """SQL dialect name for parsing answers, read from the project profile (not hard-coded here)."""
    from t2sql.core.config import REPO_ROOT
    from t2sql.core.profile import load_profile
    from t2sql.dialects import get_dialect

    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    return get_dialect(profile.dialect).sqlglot_name


def augment_rows(
    rows: Sequence[dict[str, Any]],
    schema: SchemaInfo,
    dictionary: Dictionary,
    ref_now: datetime,
    seed: int | str,
    fraction: float = 0.15,
    sqlglot_dialect: str | None = None,
) -> list[dict[str, Any]]:
    """New chat rows (one per selected input row) with a different schema presentation.

    About `fraction` of the input rows are chosen (deterministic per seed). Each chosen row keeps
    its question, answer and meta.template (so the split does not move), and gets a new context
    built by build_messages. Rows whose user turn does not have the expected shape are skipped.
    """
    from t2sql.validation.verify import tables_in_sql

    dialect = sqlglot_dialect or _default_sqlglot_dialect()
    known = schema.table_names
    rng = random.Random(f"schema_aug_pick:{seed}")
    out: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        if rng.random() >= fraction:
            continue
        msgs = row["messages"]
        if len(msgs) != 3 or [m["role"] for m in msgs] != ["system", "user", "assistant"]:
            continue
        head, marker, question = msgs[1]["content"].rpartition(QUESTION_MARKER)
        if not marker:
            continue
        # The builder must reproduce the original user turn from (context, question). If not,
        # the format is unknown to us and the row is skipped rather than edited by string surgery.
        if build_messages(question, head, ref_now) != msgs[:2]:
            continue
        try:
            sql = json.loads(msgs[2]["content"])["sql"]
        except (ValueError, KeyError, TypeError):
            continue
        gold = tables_in_sql(sql, dialect, known)
        if not gold:
            continue
        made = _variants(schema, dictionary, ref_now, gold, f"{seed}:{index}", 1, question)
        if not made:
            continue
        context, shown = made[0]
        meta = dict(row.get("meta") or {})
        meta.update({"kind": KIND, "source_kind": meta.get("kind"), "tables": shown})
        out.append(
            {
                "kind": KIND,
                "messages": [*build_messages(question, context, ref_now), msgs[2]],
                "meta": meta,
            }
        )
    return out
