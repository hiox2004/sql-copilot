"""Schema-driven training-example generator: (question, sql, pattern, tables) candidates.

Nothing here knows our table names. It reads a ``SchemaInfo`` (introspected) and the data
dictionary, walks the foreign-key graph and fills pattern templates. Personal-data (pii)
columns are never used. Dates are anchored to the pinned "today", never to the clock.
"""

import random
from dataclasses import dataclass

from t2sql.core.dictionary_models import Dictionary
from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo

PINNED_NOW = "TIMESTAMPTZ '2026-11-05 12:00:00+00'"
_NUMERIC = ("integer", "bigint", "smallint", "numeric", "double precision", "real")
_TIME = ("timestamp", "date")
_LABELS = ("name", "title", "label", "code")
_WINDOWS = (7, 14, 30, 60, 90)


@dataclass(frozen=True)
class Candidate:
    question: str
    sql: str
    pattern: str
    tables: tuple[str, ...]


class _Ctx:
    def __init__(self, schema: SchemaInfo, dictionary: Dictionary | None, seed: int):
        self.schema = schema
        self.dictionary = dictionary
        self.rng = random.Random(seed)
        self.out: list[Candidate] = []

    def pii(self, table: str, col: str) -> bool:
        if self.dictionary is None or table not in self.dictionary.tables:
            return False
        c = self.dictionary.tables[table].columns.get(col)
        return bool(c and c.pii)

    def noun(self, table: str) -> str:
        """Plural noun for a table: first dictionary synonym, else the table name."""
        if self.dictionary and table in self.dictionary.tables:
            syn = self.dictionary.tables[table].synonyms
            if syn:
                return str(syn[0]).lower()
        return table.replace("_", " ")

    def words(self, col: str) -> str:
        return col.removesuffix("_cents").replace("_", " ")

    def ok_cols(self, t: TableInfo) -> list[ColumnInfo]:
        return [c for c in t.columns if not self.pii(t.name, c.name)]

    def phrase(self, options: list[str]) -> str:
        return self.rng.choice(options)

    def add(self, q: str, sql: str, pattern: str, *tables: str) -> None:
        self.out.append(Candidate(q, sql, pattern, tuple(tables)))


def _fk_cols(t: TableInfo) -> set[str]:
    return {c for fk in t.foreign_keys for c in fk.columns}


def _is_numeric(c: ColumnInfo) -> bool:
    return c.data_type in _NUMERIC


def _is_time(c: ColumnInfo) -> bool:
    return c.data_type.startswith(_TIME)


def _measures(ctx: _Ctx, t: TableInfo) -> list[ColumnInfo]:
    skip = _fk_cols(t) | set(t.primary_key)
    return [
        c
        for c in ctx.ok_cols(t)
        if _is_numeric(c) and c.name not in skip and c.name != "id" and not c.name.endswith("_id")
    ]


def _enums(ctx: _Ctx, t: TableInfo) -> list[ColumnInfo]:
    return [c for c in ctx.ok_cols(t) if c.enum_values]


def _times(ctx: _Ctx, t: TableInfo) -> list[ColumnInfo]:
    return [c for c in ctx.ok_cols(t) if _is_time(c)]


def _label(ctx: _Ctx, t: TableInfo) -> str | None:
    cols = {c.name: c for c in ctx.ok_cols(t)}
    for name in _LABELS:
        if name in cols and cols[name].data_type in ("text", "character varying"):
            return name
    return None


def _pk(ctx: _Ctx, t: TableInfo) -> str | None:
    if len(t.primary_key) == 1 and not ctx.pii(t.name, t.primary_key[0]):
        return t.primary_key[0]
    return None


def _value_expr(col: ColumnInfo) -> tuple[str, str]:
    """(sql expression, unit word). Cents are reported as dollars."""
    if col.name.endswith("_cents"):
        return f"{col.name} / 100.0", "dollars"
    return col.name, ""


def _single_fks(t: TableInfo):
    return [fk for fk in t.foreign_keys if len(fk.columns) == 1 and len(fk.ref_columns) == 1]


def _simple(ctx: _Ctx, t: TableInfo) -> None:
    n = ctx.noun(t.name)
    ctx.add(
        ctx.phrase(
            [f"How many {n} are there?", f"Count the {n}.", f"What is the total number of {n}?"]
        ),
        f"SELECT COUNT(*) AS n FROM {t.name}",
        "count",
        t.name,
    )
    for c in _enums(ctx, t):
        v = ctx.rng.choice(c.enum_values)
        w = ctx.words(c.name)
        ctx.add(
            ctx.phrase(
                [
                    f"How many {n} have {w} {v}?",
                    f"Count {n} where {w} is {v}.",
                    f"Number of {n} with {w} '{v}'",
                ]
            ),
            f"SELECT COUNT(*) AS n FROM {t.name} WHERE {c.name} = '{v}'",
            "filtered_count",
            t.name,
        )
        ctx.add(
            ctx.phrase(
                [
                    f"How many {n} are there per {w}?",
                    f"Break down {n} by {w}.",
                    f"Count of {n} for each {w}",
                ]
            ),
            f"SELECT {c.name}, COUNT(*) AS n FROM {t.name} "
            f"GROUP BY {c.name} ORDER BY n DESC, {c.name}",
            "group_count",
            t.name,
        )
        ctx.add(
            ctx.phrase(
                [
                    f"What percentage of {n} have {w} {v}?",
                    f"Share of {n} with {w} {v}, in percent.",
                ]
            ),
            f"SELECT ROUND(100.0 * COUNT(*) FILTER (WHERE {c.name} = '{v}') "
            f"/ NULLIF(COUNT(*), 0), 2) AS pct FROM {t.name}",
            "ratio",
            t.name,
        )


def _measure_patterns(ctx: _Ctx, t: TableInfo) -> None:
    n = ctx.noun(t.name)
    pk = _pk(ctx, t)
    for m in _measures(ctx, t):
        expr, unit = _value_expr(m)
        w = ctx.words(m.name)
        suffix = f" in {unit}" if unit else ""
        ctx.add(
            ctx.phrase(
                [f"What is the total {w} of all {n}{suffix}?", f"Sum of {w} across {n}{suffix}."]
            ),
            f"SELECT ROUND(SUM({expr}), 2) AS total FROM {t.name}",
            "sum",
            t.name,
        )
        ctx.add(
            ctx.phrase(
                [f"What is the average {w} of {n}{suffix}?", f"Average {w} per row in {n}{suffix}."]
            ),
            f"SELECT ROUND(AVG({expr}), 2) AS average FROM {t.name}",
            "avg",
            t.name,
        )
        if pk:
            k = ctx.rng.choice((3, 5, 10))
            ctx.add(
                ctx.phrase(
                    [
                        f"Top {k} {n} by {w}{suffix}.",
                        f"Which {k} {n} have the highest {w}?",
                        f"List the {k} {n} with the largest {w}.",
                    ]
                ),
                f"SELECT {pk}, {expr} AS {w.replace(' ', '_')} FROM {t.name} "
                f"WHERE {m.name} IS NOT NULL ORDER BY {m.name} DESC, {pk} ASC LIMIT {k}",
                "top_n",
                t.name,
            )
    for ts in _times(ctx, t):
        w = ctx.words(ts.name)
        days = ctx.rng.choice(_WINDOWS)
        ctx.add(
            ctx.phrase(
                [
                    f"How many {n} have {w} in the last {days} days?",
                    f"Count {n} with {w} within the past {days} days.",
                    f"Number of {n} whose {w} is in the last {days} days",
                ]
            ),
            f"SELECT COUNT(*) AS n FROM {t.name} "
            f"WHERE {ts.name} >= {PINNED_NOW} - INTERVAL '{days} days' "
            f"AND {ts.name} <= {PINNED_NOW}",
            "last_n_days",
            t.name,
        )
        ctx.add(
            ctx.phrase(
                [
                    f"How many {n} per month by {w}?",
                    f"Monthly count of {n} based on {w}.",
                    f"Show the number of {n} for each month of {w}.",
                ]
            ),
            f"SELECT to_char(date_trunc('month', {ts.name}), 'YYYY-MM') AS month, COUNT(*) AS n "
            f"FROM {t.name} WHERE {ts.name} IS NOT NULL GROUP BY 1 ORDER BY 1",
            "month_bucket",
            t.name,
        )


def _join_patterns(ctx: _Ctx, t: TableInfo) -> None:
    n = ctx.noun(t.name)
    for fk in _single_fks(t):
        if fk.ref_table == t.name or fk.ref_table not in ctx.schema.table_names:
            continue
        if ctx.pii(t.name, fk.columns[0]):
            continue
        parent = ctx.schema.table(fk.ref_table)
        pn = ctx.noun(parent.name)
        fkc, rc = fk.columns[0], fk.ref_columns[0]
        lab = _label(ctx, parent)
        if lab:
            ctx.add(
                ctx.phrase(
                    [
                        f"Which {pn} have the most {n}? Show the top 5.",
                        f"Top 5 {pn} by number of {n}.",
                        f"List the 5 {pn} with the most {n}.",
                    ]
                ),
                f"SELECT p.{lab}, COUNT(*) AS n FROM {t.name} c "
                f"JOIN {parent.name} p ON c.{fkc} = p.{rc} "
                f"GROUP BY p.{lab}, p.{rc} ORDER BY n DESC, p.{lab} ASC LIMIT 5",
                "fk_join",
                t.name,
                parent.name,
            )
        ctx.add(
            ctx.phrase(
                [
                    f"How many {pn} have no {n}?",
                    f"Count {pn} that never have any {n}.",
                    f"Number of {pn} without {n}",
                ]
            ),
            f"SELECT COUNT(*) AS n FROM {parent.name} p WHERE NOT EXISTS "
            f"(SELECT 1 FROM {t.name} c WHERE c.{fkc} = p.{rc})",
            "anti_join",
            parent.name,
            t.name,
        )
        k = ctx.rng.choice((2, 3, 5))
        ctx.add(
            ctx.phrase(
                [
                    f"Which {pn} have more than {k} {n}?",
                    f"List {pn} with over {k} {n}.",
                    f"{pn.capitalize()} that have more than {k} {n}",
                ]
            ),
            f"SELECT {fkc}, COUNT(*) AS n FROM {t.name} WHERE {fkc} IS NOT NULL "
            f"GROUP BY {fkc} HAVING COUNT(*) > {k} ORDER BY n DESC, {fkc} ASC",
            "having",
            t.name,
        )
        for fk2 in _single_fks(parent):
            if (
                fk2.ref_table in (t.name, parent.name)
                or fk2.ref_table not in ctx.schema.table_names
            ):
                continue
            gp = ctx.schema.table(fk2.ref_table)
            glab = _label(ctx, gp)
            if not glab:
                continue
            gn = ctx.noun(gp.name)
            gcol, grc = fk2.columns[0], fk2.ref_columns[0]
            ctx.add(
                ctx.phrase(
                    [
                        f"How many {n} does each of the {gn} have through their {pn}?",
                        f"Count {n} per {gn} (via {pn}).",
                    ]
                ),
                f"SELECT g.{glab}, COUNT(*) AS n FROM {t.name} c "
                f"JOIN {parent.name} p ON c.{fkc} = p.{rc} "
                f"JOIN {gp.name} g ON p.{gcol} = g.{grc} "
                f"GROUP BY g.{glab}, g.{grc} ORDER BY n DESC, g.{glab} ASC",
                "two_hop_join",
                t.name,
                parent.name,
                gp.name,
            )


def generate_all(
    schema: SchemaInfo, dictionary: Dictionary | None, seed: int = 0
) -> list[Candidate]:
    """Every pattern applied to every fitting table/column. Deterministic for a given seed."""
    ctx = _Ctx(schema, dictionary, seed)
    for t in sorted(schema.tables, key=lambda x: x.name):
        _simple(ctx, t)
        _measure_patterns(ctx, t)
        _join_patterns(ctx, t)
    return ctx.out
