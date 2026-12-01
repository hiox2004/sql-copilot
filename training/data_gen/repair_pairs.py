"""Repair training rows: teach the model to fix a failed query from the database error.

For each verified row we break its SQL in one realistic way (the kinds seen in eval failures), run
the broken SQL through the real verify step (Guard, then plain EXPLAIN), and keep it only when the
database fails for the expected reason. The training target is the ORIGINAL verified SQL.

The prompt turns are built by the shared builders: system and question turns are the row's own
(from t2sql.generation.prompt.build_messages), the repair turn is build_repair_message with the
same repair_hint the repair loop uses. Nothing here invents its own message format.

Row shape: {"kind": "repair", "corruption": <kind>, "messages": [system, user(question),
assistant(broken JSON), user(repair message), assistant(original JSON)]}.

Usage (needs the database):
    python -m training.data_gen.repair_pairs --n 500 --seed 0 --out data/training/repair.jsonl
Only rows of data/training/train.jsonl are used as sources, and at most 1 in 3 of them is corrupted.
"""

from __future__ import annotations

import json
import math
import random
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp

from t2sql.core.schema_models import SchemaInfo
from t2sql.generation.prompt import build_repair_message
from t2sql.validation.verify import Verdict, repair_hint

Verify = Callable[[str], Verdict]
_QUESTION_MARK = "\n\n## Question\n"
_INVENTED_SUFFIXES = ("_value", "_label", "_total", "_count", "_code")
TRIES_PER_KIND = 3  # different corruption sites per (row, kind) before giving up
MAX_SHARE = 0.30  # no single corruption kind may exceed this share of the output
SOURCE_SHARE = 3  # corrupt at most 1 of every SOURCE_SHARE source rows

# Expected database error for each kind (matched with re.search on the verify error line).
# A corruption counts only when the database fails with this, i.e. for the intended reason.
EXPECTED: dict[str, str] = {
    "misspelled_column": r'column (?:"?\w+"?\.)?"?{tok}"? does not exist',
    "invented_column": r'column (?:"?\w+"?\.)?"?{tok}"? does not exist',
    "missing_join": r'missing FROM-clause entry for table "?{tok}"?',
    "date_interval": r"invalid input syntax for type interval",
    "missing_group_by": r"must appear in the GROUP BY clause",
    "alias_misuse": r'column "?{tok}"? does not exist',
}


@dataclass
class _Ctx:
    rng: random.Random
    table_columns: dict[str, frozenset[str]]  # table -> visible (non-PII) column names
    column_names: frozenset[str]  # every real column name in the schema, PII included
    blocked_names: frozenset[str]  # names of PII columns: never used in corruption or hints


@dataclass
class RepairCounts:
    """Per corruption kind: how many tries produced SQL, and how each try ended."""

    produced: Counter = field(default_factory=Counter)
    kept: Counter = field(default_factory=Counter)
    no_failure: Counter = field(default_factory=Counter)
    other_error: Counter = field(default_factory=Counter)
    not_applicable: Counter = field(default_factory=Counter)
    duplicate: Counter = field(default_factory=Counter)
    rows_unverified: int = 0  # the verified SQL itself failed verify now: row skipped


def question_and_sql(row: dict[str, Any]) -> tuple[str, str]:
    """The question and the verified SQL of one chat row (build_dataset.to_record shape)."""
    user = row["messages"][1]["content"]
    question = user.rsplit(_QUESTION_MARK, 1)[-1].strip()
    sql = json.loads(row["messages"][-1]["content"])["sql"]
    return question, sql


# --- corruptions: each takes the parsed SELECT (mutated in place), returns (tree, pattern) or None


def _select_aliases(tree: exp.Select) -> set[str]:
    return {e.alias.lower() for e in tree.expressions if isinstance(e, exp.Alias) and e.alias}


def _column_refs(tree: exp.Select, ctx: _Ctx) -> list[exp.Column]:
    aliases = _select_aliases(tree)
    return [
        c
        for c in tree.find_all(exp.Column)
        if c.name.lower() in ctx.column_names
        and c.name.lower() not in ctx.blocked_names
        and c.name.lower() not in aliases
    ]


def _typo(name: str, rng: random.Random) -> str | None:
    if len(name) < 4:
        return None
    i = rng.randrange(1, len(name) - 1)
    if rng.random() < 0.5:
        return name[:i] + name[i + 1 :]  # drop one letter
    return name[:i] + name[i + 1] + name[i] + name[i + 2 :]  # swap two letters


def _misspelled_column(tree: exp.Select, ctx: _Ctx):
    cols = _column_refs(tree, ctx)
    if not cols:
        return None
    col = ctx.rng.choice(cols)
    new = _typo(col.name.lower(), ctx.rng)
    if not new or new in ctx.column_names or new in ctx.blocked_names:
        return None
    col.set("this", exp.to_identifier(new))
    return tree, EXPECTED["misspelled_column"].format(tok=re.escape(new))


def _invented_column(tree: exp.Select, ctx: _Ctx):
    cols = _column_refs(tree, ctx)
    if not cols:
        return None
    col = ctx.rng.choice(cols)
    new = col.name.lower() + ctx.rng.choice(_INVENTED_SUFFIXES)
    if new in ctx.column_names or new in ctx.blocked_names:
        return None
    col.set("this", exp.to_identifier(new))
    return tree, EXPECTED["invented_column"].format(tok=re.escape(new))


def _from_tables(tree: exp.Select, ctx: _Ctx) -> dict[str, str]:
    """Qualifier (alias or table name) -> real table name, for known tables in FROM/JOIN."""
    out: dict[str, str] = {}
    for t in tree.find_all(exp.Table):
        name = t.name.lower()
        if name not in ctx.table_columns:
            continue
        out[name] = name
        if t.alias:
            out[t.alias.lower()] = name
    return out


def _wrong_qualifier(tree: exp.Select, ctx: _Ctx):
    """A column gets a table qualifier of a table that does not have it.

    Qualified columns get another table's name. Unqualified ones (most training SQL) get a
    qualifier naming a table without that column: a FROM table, or one the query never reads
    (the database then says "missing FROM-clause entry").
    """
    tables = _from_tables(tree, ctx)
    aliases = _select_aliases(tree)
    refs = [
        c
        for c in tree.find_all(exp.Column)
        if c.name.lower() in ctx.column_names
        and c.name.lower() not in ctx.blocked_names
        and c.name.lower() not in aliases
        and (not c.table or c.table.lower() in tables)
    ]
    ctx.rng.shuffle(refs)
    for col in refs:
        name = col.name.lower()
        own = tables[col.table.lower()] if col.table else None
        others = sorted(
            t for t in ctx.table_columns if t != own and name not in ctx.table_columns[t]
        )
        if not others:
            continue
        other = ctx.rng.choice(others)
        col.set("table", exp.to_identifier(other))
        o, n = re.escape(other), re.escape(name)
        pattern = (
            rf"column {o}\.{n} does not exist"
            rf'|invalid reference to FROM-clause entry|missing FROM-clause entry for table "?{o}"?'
        )
        return tree, pattern
    return None


def _missing_join(tree: exp.Select, ctx: _Ctx):
    joins = list(tree.args.get("joins") or [])
    ctx.rng.shuffle(joins)
    for join in joins:
        ref = (join.this.alias or join.this.name or "").lower()
        if not ref or ref in ctx.blocked_names:
            continue
        used = any(
            c.table and c.table.lower() == ref and c.find_ancestor(exp.Join) is None
            for c in tree.find_all(exp.Column)
        )
        if not used:
            continue
        tree.set("joins", [j for j in joins if j is not join])
        return tree, EXPECTED["missing_join"].format(tok=re.escape(ref))
    return None


def _date_interval(tree: exp.Select, ctx: _Ctx):
    intervals = [iv for iv in tree.find_all(exp.Interval) if isinstance(iv.this, exp.Literal)]
    if not intervals:
        return None
    iv = ctx.rng.choice(intervals)
    text = iv.this.this or ""
    broken = re.sub(r"\bdays?\b", "dayz", text)
    if broken == text:
        broken = text + " dayz"
    iv.set("this", exp.Literal.string(broken))
    return tree, EXPECTED["date_interval"]


def _missing_group_by(tree: exp.Select, ctx: _Ctx):
    if not tree.args.get("group"):
        return None
    tree.set("group", None)
    return tree, EXPECTED["missing_group_by"]


def _alias_misuse(tree: exp.Select, ctx: _Ctx):
    names = sorted(
        {
            e.alias.lower()
            for e in tree.expressions
            if isinstance(e, exp.Alias)
            and e.alias
            and e.alias.lower() not in ctx.column_names
            and e.alias.lower() not in ctx.blocked_names
        }
    )
    if not names:
        return None
    name = ctx.rng.choice(names)
    tree.where(f"{name} IS NOT NULL", copy=False)  # a select alias is not visible in WHERE
    return tree, EXPECTED["alias_misuse"].format(tok=re.escape(name))


# enum_case is deliberately absent: a wrong-case literal returns zero rows without an error, so the
# repair loop has nothing to react to. Such rows would teach a fix the model cannot see.
KINDS: dict[str, Callable[[exp.Select, _Ctx], Any]] = {
    "misspelled_column": _misspelled_column,
    "invented_column": _invented_column,
    "wrong_qualifier": _wrong_qualifier,
    "missing_join": _missing_join,
    "date_interval": _date_interval,
    "missing_group_by": _missing_group_by,
    "alias_misuse": _alias_misuse,
}


def _blocked_word_in(text: str, blocked_names: frozenset[str]) -> bool:
    words = set(re.findall(r"[A-Za-z_]\w*", text.lower()))
    return bool(words & blocked_names)


def _enforce_share(rows: list[dict[str, Any]], share: float = MAX_SHARE) -> list[dict[str, Any]]:
    """Drop the last rows of any kind above `share` of the output, until no kind is above it."""
    rows = list(rows)
    while rows:
        counts = Counter(r["corruption"] for r in rows)
        total = len(rows)
        kind, top = max(counts.items(), key=lambda kv: kv[1])
        if top <= share * total:
            break
        drop = max(i for i, r in enumerate(rows) if r["corruption"] == kind)
        del rows[drop]
    return rows


def _build_rows(
    verified_rows: list[dict[str, Any]],
    schema: SchemaInfo,
    dictionary: Any,
    seed: int,
    per_row: int,
    verify: Verify,
    sqlglot_dialect: str,
    *,
    max_total: int | None = None,
) -> tuple[list[dict[str, Any]], RepairCounts]:
    blocked = frozenset(dictionary.blocked_columns())
    blocked_names = frozenset(c for _, c in blocked)
    table_columns = {
        t.name: frozenset(c.name for c in t.columns if (t.name, c.name) not in blocked)
        for t in schema.tables
    }
    column_names = frozenset(c.name for t in schema.tables for c in t.columns)
    # With max_total, no kind may grow past MAX_SHARE of the target size during the build.
    kind_cap = math.floor(MAX_SHARE * max_total) if max_total else None
    rng = random.Random(seed)
    counts = RepairCounts()
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for row in verified_rows:
        if max_total is not None and len(rows) >= max_total:
            break
        messages = row["messages"]
        if [m["role"] for m in messages[:2]] != ["system", "user"]:
            raise ValueError("expected a [system, user, ..., assistant] chat row")
        question, original = question_and_sql(row)
        if not verify(original).ok:
            counts.rows_unverified += 1
            continue
        try:
            base = sqlglot.parse_one(original, read=sqlglot_dialect)
        except sqlglot.errors.SqlglotError:
            continue
        if not isinstance(base, exp.Select):
            continue
        kinds = list(KINDS)
        rng.shuffle(kinds)
        made = 0
        for kind in kinds:
            if made >= per_row:
                break
            if kind_cap is not None and sum(1 for r in rows if r["corruption"] == kind) >= kind_cap:
                continue
            for _ in range(TRIES_PER_KIND):  # different corruption sites until one is kept
                ctx = _Ctx(rng, table_columns, column_names, blocked_names)
                tree = sqlglot.parse_one(original, read=sqlglot_dialect)
                out = KINDS[kind](tree, ctx)
                if out is None:
                    counts.not_applicable[kind] += 1
                    continue
                tree, pattern = out
                corrupted = tree.sql(dialect=sqlglot_dialect)
                if " ".join(corrupted.split()) == " ".join(original.split()):
                    counts.not_applicable[kind] += 1
                    continue
                counts.produced[kind] += 1
                verdict = verify(corrupted)
                if verdict.ok:
                    counts.no_failure[kind] += 1
                    continue
                hint = repair_hint(
                    verdict.error,
                    corrupted,
                    schema,
                    sqlglot_dialect=sqlglot_dialect,
                    blocked_columns=blocked,
                )
                if not re.search(pattern, verdict.error) or _blocked_word_in(
                    verdict.error + "\n" + hint, blocked_names
                ):
                    counts.other_error[kind] += 1
                    continue
                key = (question, " ".join(corrupted.split()))
                if key in seen:
                    counts.duplicate[kind] += 1
                    continue
                seen.add(key)
                broken = json.dumps({"sql": corrupted, "assumptions": []}, ensure_ascii=False)
                answer = json.dumps({"sql": original, "assumptions": []}, ensure_ascii=False)
                rows.append(
                    {
                        "kind": "repair",
                        "corruption": kind,
                        "messages": [
                            *messages[:2],
                            {"role": "assistant", "content": broken},
                            build_repair_message(verdict.error, hint),
                            {"role": "assistant", "content": answer},
                        ],
                    }
                )
                counts.kept[kind] += 1
                made += 1
                break
    return rows, counts


def make_repair_rows(
    verified_rows: list[dict[str, Any]],
    schema: SchemaInfo,
    dictionary: Any,
    seed: int,
    per_row: int = 1,
    *,
    verify: Verify | None = None,
    sqlglot_dialect: str | None = None,
) -> list[dict[str, Any]]:
    """Repair rows for verified chat rows. `verify` is the real verify step (see verify_sql).

    Injected so this module stays free of database code. Each kept row teaches: broken SQL + the
    real database error + schema facts -> the original verified SQL. At most `per_row` per input.
    """
    if verify is None or sqlglot_dialect is None:
        raise ValueError("verify and sqlglot_dialect are required (use verify_sql on a connection)")
    rows, _ = _build_rows(verified_rows, schema, dictionary, seed, per_row, verify, sqlglot_dialect)
    return rows


def main() -> int:
    import argparse
    import random as _random

    import psycopg
    from training.data_gen.profile_args import add_profile_argument, load_active_profile

    from t2sql.core.config import REPO_ROOT, Settings
    from t2sql.dialects import get_dialect
    from t2sql.retrieval.dictionary import load_dictionary
    from t2sql.validation.verify import verify_sql

    parser = argparse.ArgumentParser()
    parser.add_argument("--train", default=str(REPO_ROOT / "data" / "training" / "train.jsonl"))
    parser.add_argument("--n", type=int, default=500, help="target number of repair rows")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--per-row", type=int, default=2)
    parser.add_argument("--out", default=str(REPO_ROOT / "data" / "training" / "repair.jsonl"))
    add_profile_argument(parser)
    args = parser.parse_args()

    with open(args.train, encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    # Only train rows are sources. A seeded shuffle picks which ones get corrupted (1 in 3 at most).
    order = list(range(len(rows)))
    _random.Random(args.seed).shuffle(order)
    sources = [rows[i] for i in order[: len(rows) // SOURCE_SHARE]]

    settings = Settings.from_env()
    active = load_active_profile(args.profile)
    profile = active.profile
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    dialect = get_dialect(profile.dialect)
    blocked = dictionary.blocked_columns()
    with psycopg.connect(settings.ro_dsn) as conn:
        schema = dialect.introspect(conn, profile.schema_name)

        def verify(sql: str) -> Verdict:
            return verify_sql(
                conn,
                sql,
                dialect=dialect,
                allowed_tables=set(dictionary.tables),
                blocked_columns=blocked,
            )

        out, counts = _build_rows(
            sources,
            schema,
            dictionary,
            args.seed,
            args.per_row,
            verify,
            dialect.sqlglot_name,
            max_total=args.n,
        )
    out = _enforce_share(out)
    with open(args.out, "w", encoding="utf-8") as fh:
        for rec in out:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    final = Counter(r["corruption"] for r in out)
    print(f"sources: {len(sources)} of {len(rows)} train rows; wrote {len(out)} to {args.out}")
    print(f"rows skipped, verified SQL failed verify now: {counts.rows_unverified}")
    print(
        f"{'kind':18} {'final':>5} {'produced':>8} {'kept':>5} {'dup':>4} "
        f"{'no_fail':>8} {'other':>6} {'n/a':>5}"
    )
    for kind in KINDS:
        print(
            f"{kind:18} {final[kind]:>5} {counts.produced[kind]:>8} {counts.kept[kind]:>5} "
            f"{counts.duplicate[kind]:>4} {counts.no_failure[kind]:>8} "
            f"{counts.other_error[kind]:>6} {counts.not_applicable[kind]:>5}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
