"""Few-shot example store for arm B1 (task R1, docs/audit/11-example-store.md).

Reads the verified pool (template questions) and the gate-passed paraphrases, applies the
exclusions and balance rules, and writes data/training/examples_b1.jsonl in the train.jsonl row
format. t2sql.retrieval.examples.load_training_jsonl reads it unchanged.

No model, no GPU, no database: the guard, the PII list, the golden set and the dictionary all come
from files in the repo. Output is deterministic (seeded, sorted before every random choice).

Usage: python -m training.data_gen.build_example_store [--profile ID] [--out PATH]
       [--pool PATH --verbalized PATH --conflicts PATH]

--profile picks data/profiles/<id>.yaml (saas by default); its ref_now dates the prompt. The pool
and verbalized inputs default to the saas files; another database passes its own.
"""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from training.data_gen import build_dataset as bd
from training.data_gen.assumptions import with_assumptions
from training.data_gen.gates import gate_reject
from training.data_gen.profile_args import add_profile_argument, load_active_profile

from t2sql.core.config import REPO_ROOT
from t2sql.dialects import get_dialect
from t2sql.generation.prompt import build_messages
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.validation.guard import GuardViolation, guard_sql

POOL_PATH = REPO_ROOT / "data" / "training" / "pool_b1.jsonl"
VERBALIZED_PATH = REPO_ROOT / "data" / "training" / "verbalized_kept.jsonl"
CONFLICTS_PATH = REPO_ROOT / "data" / "training" / "definition_conflicts.jsonl"
OUT_PATH = REPO_ROOT / "data" / "training" / "examples_b1.jsonl"

SEED = bd.SEED
PER_SQL_CAP = 2  # rows per normalised SQL (a template row first, then paraphrases)
SKELETON_CAP = bd.B1_SKELETON_CAP  # 12 rows per structural skeleton
SINGLE_MAX_SHARE = 0.40  # single-table rows as a share of the store
TWIN_RATIO = bd.B1_TWIN_RATIO  # 0.9, difflib on normalised SQL, against ALL golden items


@dataclass(frozen=True)
class Cand:
    question: str
    sql: str
    tables: tuple[str, ...]
    pattern: str
    template: str
    source: str  # "template" or "paraphrase"
    template_question: str


def _norm_q(question: str) -> str:
    return " ".join(question.lower().split()).rstrip("?. ")


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def pool_cands(rows: list[dict]) -> list[Cand]:
    out = []
    for r in rows:
        q = str(r["question"]).strip()
        out.append(
            Cand(
                question=q,
                sql=str(r["sql"]).strip(),
                tables=tuple(sorted(r.get("tables") or [])),
                pattern=str(r["pattern"]),
                template=str(r["template"]),
                source="template",
                template_question=q,
            )
        )
    return out


def _template_of(row: dict) -> str:
    """The row's template id. Six verbalized rows lack one: use template_key's fallback."""
    if row.get("template"):
        return str(row["template"])
    tables = row.get("tables") or []
    return f"{row['pattern']}|{tables[0] if tables else ''}"


def paraphrase_cands(rows: list[dict], gate=gate_reject) -> tuple[list[Cand], Counter]:
    """Paraphrases that pass every gate in gates.py. A gate that fires drops the candidate."""
    drops: Counter = Counter()
    out = []
    for r in rows:
        sql = str(r["sql"]).strip()
        tq = str(r.get("template_question") or "").strip()
        for cand in r.get("candidates") or []:
            q = str(cand.get("question") or "").strip()
            if not q:
                drops["empty"] += 1
                continue
            if _norm_q(q) == _norm_q(tq):
                drops["same_as_template"] += 1
                continue
            reason = gate(q, sql, template_question=tq)
            if reason is not None:
                drops[f"gate:{reason}"] += 1
                continue
            out.append(
                Cand(
                    question=q,
                    sql=sql,
                    tables=tuple(sorted(r.get("tables") or [])),
                    pattern=str(r["pattern"]),
                    template=_template_of(r),
                    source="paraphrase",
                    template_question=tq,
                )
            )
    return out, drops


def _pii_hit(sql: str, tables: tuple[str, ...], pii: set[tuple[str, str]], dialect: str) -> bool:
    """True when the SQL names a PII column of one of its own tables (name match, conservative)."""
    names = {c for t, c in pii if t in tables}
    if not names:
        return False
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except SqlglotError:
        return False  # unparseable is caught by guard_sql
    used = {c.name.lower() for c in tree.find_all(exp.Column)}
    return bool(used & names)


def filter_cands(
    cands: list[Cand],
    *,
    dictionary,
    dialect,
    golden: list[tuple[str, str]],
    conflicts: set[str],
    sqlglot_name: str | None,
) -> tuple[list[Cand], Counter]:
    """Drop exact duplicates, golden twins, definition conflicts, PII and guard refusals.

    `conflicts` holds normalised SQL. The conflict file pairs a question with the SQL that breaks a
    definition; only 4 of its questions still exist in the candidates, while 15 of its SQL do, so
    the SQL itself is the unit that is banned (every row with that SQL goes).
    """
    stats: Counter = Counter()
    known = set(dictionary.tables)
    pii = {(t.lower(), c.lower()) for t, c in dictionary.blocked_columns()}
    twin_cache: dict[str, str | None] = {}
    seen: set[tuple[str, str]] = set()
    out = []
    for c in cands:
        norm = bd.norm_sql(c.sql, sqlglot_name)
        key = (_norm_q(c.question), norm)
        if key in seen:
            stats["duplicate"] += 1
            continue
        seen.add(key)
        if norm not in twin_cache:
            twin_cache[norm] = bd.golden_twin(norm, golden)
        if twin_cache[norm] is not None:
            stats[f"golden_twin:{c.source}"] += 1
            continue
        if norm in conflicts:
            stats[f"definition_conflict:{c.source}"] += 1
            continue
        if _pii_hit(c.sql, c.tables, pii, sqlglot_name or ""):
            stats[f"pii:{c.source}"] += 1
            continue
        try:
            guard_sql(c.sql, dialect=dialect, allowed_tables=known, blocked_columns=pii)
        except GuardViolation as exc:
            stats[f"guard:{exc.rule}:{c.source}"] += 1
            continue
        out.append(c)
    return out, stats


def balance(
    cands: list[Cand], sqlglot_name: str | None, seed: int = SEED
) -> tuple[list[Cand], Counter]:
    """Per-SQL cap (all rows), per-skeleton cap (single-table only), then the single share.

    Join and multi-table rows are kept whole apart from the per-SQL cap: the skeleton cap would
    remove about 105 of them (MEASURED, see docs/audit/11-example-store.md), and R1 asks to keep
    them all. Seeded and sorted before every random choice.
    """
    rng = random.Random(f"example_store_b1:{seed}")
    stats: Counter = Counter()

    by_sql: dict[str, list[Cand]] = {}
    for c in sorted(cands, key=lambda c: (c.template, c.source, c.question, c.sql)):
        by_sql.setdefault(bd.norm_sql(c.sql, sqlglot_name), []).append(c)
    kept: list[Cand] = []
    for norm in sorted(by_sql):
        members = by_sql[norm]
        tmpl = [m for m in members if m.source == "template"]
        para = [m for m in members if m.source == "paraphrase"]
        rng.shuffle(tmpl)
        rng.shuffle(para)
        ordered = tmpl[:1] + para + tmpl[1:]  # one template row first, then paraphrases
        kept.extend(ordered[:PER_SQL_CAP])
        stats["sql_cap_drop"] += max(0, len(ordered) - PER_SQL_CAP)

    by_skel: dict[str, list[Cand]] = {}
    others = []
    for c in kept:
        if bd.shape_bucket(c.sql, sqlglot_name) != "single":
            others.append(c)
            continue
        by_skel.setdefault(repr(bd.b1_skeleton(c.sql, sqlglot_name)), []).append(c)
    singles = []
    for key in sorted(by_skel):
        members = by_skel[key]
        rng.shuffle(members)
        singles.extend(members[:SKELETON_CAP])
        stats["skeleton_cap_drop"] += max(0, len(members) - SKELETON_CAP)
    # s <= share * (s + o)  <=>  s <= o * share / (1 - share)
    max_singles = int(len(others) * SINGLE_MAX_SHARE / (1 - SINGLE_MAX_SHARE))
    if len(singles) > max_singles:
        singles = sorted(rng.sample(singles, max_singles), key=lambda c: (c.template, c.question))
        stats["single_share_drop"] = len(kept) - len(others) - len(singles)
    final = sorted(others + singles, key=lambda c: (c.template, c.source, c.question, c.sql))
    return final, stats


def to_row(c: Cand, dictionary, ref_now: datetime) -> dict:
    messages = build_messages(c.question, "", ref_now)
    answer = json.dumps({"sql": c.sql, "assumptions": []}, ensure_ascii=False)
    row = {
        "messages": [*messages, {"role": "assistant", "content": answer}],
        "meta": {
            "pattern": c.pattern,
            "template": c.template,
            "tables": list(c.tables),
            "source": c.source,
            "kind": "example_store",
        },
    }
    return with_assumptions(row, dictionary, ref_now)


def summarise(rows: list[Cand], dictionary, sqlglot_name: str | None) -> dict:
    buckets = Counter(bd.shape_bucket(c.sql, sqlglot_name) for c in rows)
    n = len(rows)
    tables = {t for c in rows for t in c.tables}
    all_tables = set(dictionary.tables)
    return {
        "size": n,
        "buckets": dict(sorted(buckets.items())),
        "join_share": round((buckets["join1"] + buckets["join2"]) / n, 4) if n else 0.0,
        "two_plus_join_share": round(buckets["join2"] / n, 4) if n else 0.0,
        "multi_table_no_join_share": round(buckets["multi_nojoin"] / n, 4) if n else 0.0,
        "single_share": round(buckets["single"] / n, 4) if n else 0.0,
        "per_source": dict(sorted(Counter(c.source for c in rows).items())),
        "tables_covered": len(tables & all_tables),
        "tables_total": len(all_tables),
        "tables_missing": sorted(all_tables - tables),
    }


def build(
    pool_rows: list[dict],
    verbalized_rows: list[dict],
    conflict_rows: list[dict],
    *,
    dictionary,
    dialect,
    golden: list[tuple[str, str]],
    sqlglot_name: str | None,
    seed: int = SEED,
    ref_now: datetime,
) -> tuple[list[dict], dict]:
    conflicts = {bd.norm_sql(r["sql"], sqlglot_name) for r in conflict_rows}
    para, para_drops = paraphrase_cands(verbalized_rows)
    cands = pool_cands(pool_rows) + para
    filtered, filt_stats = filter_cands(
        cands,
        dictionary=dictionary,
        dialect=dialect,
        golden=golden,
        conflicts=conflicts,
        sqlglot_name=sqlglot_name,
    )
    final, bal_stats = balance(filtered, sqlglot_name, seed)
    rows = [to_row(c, dictionary, ref_now) for c in final]
    stats = {
        "candidates": {
            "template": len(pool_rows),
            "paraphrase_candidates": sum(len(r.get("candidates") or []) for r in verbalized_rows),
            "paraphrase_passed_gates": len(para),
        },
        "paraphrase_drops": dict(para_drops),
        "filter_drops": dict(filt_stats),
        "balance_drops": dict(bal_stats),
        "conflict_sql": len(conflicts),
        "store": summarise(final, dictionary, sqlglot_name),
    }
    return rows, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    parser.add_argument("--pool", type=Path, default=POOL_PATH, help="verified template pool")
    parser.add_argument("--verbalized", type=Path, default=VERBALIZED_PATH)
    parser.add_argument("--conflicts", type=Path, default=CONFLICTS_PATH)
    add_profile_argument(parser)
    args = parser.parse_args(argv)

    active = load_active_profile(args.profile)
    profile = active.profile
    dictionary = load_dictionary(active.dictionary_path)
    dialect = get_dialect(profile.dialect)
    sqlglot_name = dialect.sqlglot_name
    golden = bd.golden_norms(sqlglot_name)

    rows, stats = build(
        _read_jsonl(args.pool),
        _read_jsonl(args.verbalized),
        _read_jsonl(args.conflicts),
        dictionary=dictionary,
        dialect=dialect,
        golden=golden,
        sqlglot_name=sqlglot_name,
        ref_now=active.ref_now,  # the profile's reference date
    )
    sha = bd.write_jsonl(rows, args.out)
    stats["profile"] = active.id
    stats["ref_now"] = active.ref_now.isoformat()
    stats["out"] = str(args.out)
    stats["sha256"] = sha
    print(json.dumps(stats, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
