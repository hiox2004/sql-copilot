"""Schema-driven training-example generator: (question, sql, pattern, tables) candidates.

Nothing here knows our table names. It reads a ``SchemaInfo`` (introspected) and the data
dictionary, walks the foreign-key graph and fills pattern templates. Personal-data (pii)
columns are never used. Dates are anchored to the reference "today" the caller passes (the
profile's ref_now), never to the clock.
"""

import difflib
import functools
import random
import re
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime

from t2sql.core.dictionary_models import Dictionary
from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo

_NUMERIC = ("integer", "bigint", "smallint", "numeric", "double precision", "real")
_TIME = ("timestamp", "date")
_LABELS = ("name", "title", "label", "code")
_WINDOWS = (7, 14, 30, 60, 90)
# The saas profile's pinned "today" (data/profiles/saas.yaml). generate_all takes the real one.
SAAS_REF_NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)


_DATE_STEMS = {
    "created": "creation date",
    "hired": "hire date",
    "canceled": "cancellation date",
    "paid": "payment date",
    "due": "due date",
    "ended": "end date",
    "started": "start date",
    "closed": "close date",
    "submitted": "submission date",
    "occurred": "event date",
    "read": "read date",
    "used": "use date",
    "sent": "send date",
    "opened": "open date",
}
_MASS_NOUN_ENDINGS = ("usage", "history", "pricing", "engagement", "adoption")

# Output and table alias vocabularies. Templates write markers (<n>, <v>, <c>, <p>, <g>); add()
# replaces them with a choice made from crc32 of the candidate itself, so the same candidate
# always gets the same names and no single alias dominates the pool.
COUNT_ALIASES = ("n", "cnt", "row_count", "num_rows", "total_count")
VALUE_ALIASES = ("total", "amount", "total_value", "sum_value")
AVG_ALIASES = ("average", "avg_value", "mean_value", "avg_amount")
TABLE_ALIASES = (
    ("c", "p", "g"),
    ("t", "o", "k"),
    ("s", "v", "d"),
    ("a", "b", "e"),
    ("r", "q", "j"),
)
SINGLE_TABLE_TEMPLATE_CAP = 25  # rows kept per single-table template in the training pool

# Children whose join shapes are weighted up (golden joins lean on these tables).
_PRIORITY_CHILDREN = frozenset(
    {
        "support_tickets",
        "payments",
        "ticket_comments",
        "csat_surveys",
        "invoices",
        "orders",
        "subscriptions",
    }
)
# Scope of money/volume tables (CLAUDE.md definitions): successful payments, paid invoices/orders.
_SCOPE = {
    "payments": ("status", "succeeded", "successful"),
    "invoices": ("status", "paid", "paid"),
    "orders": ("status", "paid", "paid"),
}


def _fill(question: str, sql: str, pattern: str, tables: tuple[str, ...]) -> tuple[str, str]:
    """Replace the alias markers with names chosen from the candidate's own key (crc32)."""
    key = f"{pattern}|{'|'.join(tables)}|{sql}"
    names = {
        "<n>": COUNT_ALIASES[zlib.crc32(key.encode()) % len(COUNT_ALIASES)],
        "<v>": VALUE_ALIASES[zlib.crc32(("v" + key).encode()) % len(VALUE_ALIASES)],
        "<a>": AVG_ALIASES[zlib.crc32(("a" + key).encode()) % len(AVG_ALIASES)],
    }
    triple = TABLE_ALIASES[zlib.crc32(("t" + key).encode()) % len(TABLE_ALIASES)]
    names.update({"<c>": triple[0], "<p>": triple[1], "<g>": triple[2]})
    spare = [x for x in ("h", "m", "w", "z", "y") if x not in triple]
    names["<h>"] = spare[zlib.crc32(("h" + key).encode()) % len(spare)]
    for marker, name in names.items():
        question = question.replace(marker, name)
        sql = sql.replace(marker, name)
    # Without LIMIT the sort order does not change the rows, so ASC is used unless the
    # question asks for a ranking (most, top, highest...). Spreads the DESC idiom out.
    sql = re.sub(r"GROUP BY ([^,\s]+), \1(?=[ ,]|$)", r"GROUP BY \1", sql)
    if " LIMIT " not in sql and not _ORDER_WORDS.search(question):
        sql = re.sub(r"ORDER BY (\S+) DESC", r"ORDER BY \1 ASC", sql)
    return question, sql


def template_row_cap(cand: "Candidate") -> int | None:
    """Max training rows per template: 25 for single-table templates, no cap for joins."""
    return SINGLE_TABLE_TEMPLATE_CAP if len(set(cand.tables)) == 1 else None


def humanise(col: str) -> str:
    """Natural words for a column name: 'created_at' -> 'creation date', 'mrr_cents' ->
    'monthly recurring revenue', 'unit_price_cents' -> 'unit price'."""
    name = col.replace("_cents", "")
    if "_before" in name:
        name = "prior " + name.replace("_before", "")
    name = name.replace("mrr", "monthly recurring revenue")
    if name.endswith("_at"):
        stem = name[:-3]
        return _DATE_STEMS.get(stem, stem.replace("_", " ") + " date")
    return name.replace("_", " ")


def singular(noun: str) -> str:
    """Singular of a table noun for 'have at least one X' phrasing."""
    if noun.endswith("ies"):
        return noun[:-3] + "y"
    if noun.endswith(("sses", "xes", "ches", "shes")):
        return noun[:-2]
    if noun.endswith("s") and not noun.endswith("ss"):
        return noun[:-1]
    return noun


def _sel(expr: str, alias: str) -> str:
    """Select item; drops a redundant 'x AS x' alias."""
    return expr if expr == alias else f"{expr} AS {alias}"


def _a(phrase: str) -> str:
    """'a' or 'an' in front of a phrase: 'an end date', 'a unit price'."""
    low = phrase.lower()
    an = low[:1] in ("a", "e", "i", "o") or low.startswith("hour")
    if low[:1] == "u" and not low.startswith(("un", "us", "ut", "ur")):
        an = True
    return f"{'an' if an else 'a'} {phrase}"


def _mass_fix(noun: str) -> str:
    """'api usage' is uncountable: 'Which 10 api usage records ...' reads correctly."""
    return f"{noun} records" if noun.endswith(_MASS_NOUN_ENDINGS) else noun


@dataclass(frozen=True)
class Candidate:
    question: str
    sql: str
    pattern: str
    tables: tuple[str, ...]


class _Ctx:
    def __init__(
        self, schema: SchemaInfo, dictionary: Dictionary | None, seed: int, ref_now: datetime
    ):
        if ref_now.tzinfo is None:
            raise ValueError("ref_now must include a timezone")
        self.schema = schema
        self.dictionary = dictionary
        self.rng = random.Random(seed)
        self.out: list[Candidate] = []
        self.pin_dt = ref_now  # the reference "today" (the profile's ref_now)
        # The same date as a timestamptz literal for SQL, always UTC.
        self.pin = f"TIMESTAMPTZ '{ref_now.astimezone(UTC).strftime('%Y-%m-%d %H:%M:%S')}+00'"

    def pii(self, table: str, col: str) -> bool:
        if self.dictionary is None or table not in self.dictionary.tables:
            return False
        c = self.dictionary.tables[table].columns.get(col)
        return bool(c and c.pii)

    def noun(self, table: str) -> str:
        """Plural noun for a table: first dictionary synonym, else the table name."""
        if self.dictionary and table in self.dictionary.tables:
            syn = [x for x in self.dictionary.tables[table].synonyms if " of " not in str(x)]
            if syn:
                return _mass_fix(str(syn[0]).lower())
        return _mass_fix(table.replace("_", " "))

    def words(self, col: str) -> str:
        if col.startswith("mrr"):
            # The SQL sums every subscription (no status filter), so the defined term MRR
            # must not appear in the wording: name the column literally instead.
            return f"{col} column"
        word = humanise(col)
        return "total amount" if word == "total" else word  # avoids 'the total total of'

    def ok_cols(self, t: TableInfo) -> list[ColumnInfo]:
        return [c for c in t.columns if not self.pii(t.name, c.name)]

    def phrase(self, options: list[str]) -> str:
        return self.rng.choice(options)

    def add(self, q: str, sql: str, pattern: str, *tables: str) -> None:
        q, sql = _fill(q, sql, pattern, tuple(tables))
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
    if "_cents" in col.name:  # also *_cents_before / *_cents_after
        return f"{col.name} / 100.0", "dollars"
    return col.name, ""


def expr_of(col: ColumnInfo) -> str:
    """SQL value of a column for aggregates: cents divided into dollars."""
    return _value_expr(col)[0]


def _single_fks(t: TableInfo):
    return [fk for fk in t.foreign_keys if len(fk.columns) == 1 and len(fk.ref_columns) == 1]


def _simple(ctx: _Ctx, t: TableInfo) -> None:
    n = ctx.noun(t.name)
    ctx.add(
        ctx.phrase(
            [
                f"How many {n} are there?",
                f"Count the {n}.",
                f"What is the total number of {n}?",
                f"How many {n} are there? Return the count as <n>.",
            ]
        ),
        f"SELECT COUNT(*) AS <n> FROM {t.name}",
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
            f"SELECT COUNT(*) AS <n> FROM {t.name} WHERE {c.name} = '{v}'",
            "filtered_count",
            t.name,
        )
        ctx.add(
            ctx.phrase(
                [
                    f"How many {n} are there per {w}?",
                    f"Break down {n} by {w}.",
                    f"Count of {n} for each {w}",
                    f"Show each {w} with its count of {n}, as <n>.",
                ]
            ),
            f"SELECT {c.name}, COUNT(*) AS <n> FROM {t.name} "
            f"GROUP BY {c.name} ORDER BY <n> DESC, {c.name}",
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
                [
                    f"What is the total {w} of all {n}{suffix}?",
                    f"Sum of {w} across {n}{suffix}.",
                    f"Total {w} of all {n}{suffix}, returned as total.",
                ]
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
                        f"Top {k} {n} by {w}{suffix}, showing id and {w}.",
                        f"Which {k} {n} have the highest {w}?",
                        f"List the {k} {n} with the largest {w}.",
                    ]
                ),
                f"SELECT {pk}, {_sel(expr, w.replace(' ', '_'))} FROM {t.name} "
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
                    f"How many {n} have {_a(w)} in the last {days} days?",
                    f"Count {n} with {_a(w)} within the past {days} days.",
                    f"Number of {n} whose {w} falls in the last {days} days",
                ]
            ),
            f"SELECT COUNT(*) AS <n> FROM {t.name} "
            f"WHERE {ts.name} >= {ctx.pin} - INTERVAL '{days} days' "
            f"AND {ts.name} <= {ctx.pin}",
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
            f"SELECT to_char(date_trunc('month', {ts.name}), 'YYYY-MM') AS month, COUNT(*) AS <n> "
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
                f"SELECT <p>.{lab}, COUNT(*) AS <n> FROM {t.name} <c> "
                f"JOIN {parent.name} <p> ON <c>.{fkc} = <p>.{rc} "
                f"GROUP BY <p>.{lab}, <p>.{rc} ORDER BY <n> DESC, <p>.{lab} ASC LIMIT 5",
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
            f"SELECT COUNT(*) AS <n> FROM {parent.name} <p> WHERE NOT EXISTS "
            f"(SELECT 1 FROM {t.name} <c> WHERE <c>.{fkc} = <p>.{rc})",
            "anti_join",
            parent.name,
            t.name,
        )
        k = ctx.rng.choice((2, 3, 5))
        ctx.add(
            ctx.phrase(
                [
                    f"Which {pn} have more than {k} {n}? Show the first 20 by id, with the count.",
                    f"List {pn} with over {k} {n}, first 20 by id.",
                    f"{pn.capitalize()} that have more than {k} {n}",
                ]
            ),
            f"SELECT {fkc}, COUNT(*) AS <n> FROM {t.name} WHERE {fkc} IS NOT NULL "
            f"GROUP BY {fkc} HAVING COUNT(*) > {k} ORDER BY {fkc} ASC LIMIT 20",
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
                f"SELECT <g>.{glab}, COUNT(*) AS <n> FROM {t.name} <c> "
                f"JOIN {parent.name} <p> ON <c>.{fkc} = <p>.{rc} "
                f"JOIN {gp.name} <g> ON <p>.{gcol} = <g>.{grc} "
                f"GROUP BY <g>.{glab}, <g>.{grc} ORDER BY <n> DESC, <g>.{glab} ASC LIMIT 20",
                "two_hop_join",
                t.name,
                parent.name,
                gp.name,
            )


def _extra_enum(ctx: _Ctx, t: TableInfo, c: ColumnInfo, v: str) -> None:
    n, w = ctx.noun(t.name), ctx.words(c.name)
    P, add = ctx.phrase, ctx.add
    add(
        P([f"How many {n} have {w} {v}?", f"Count the {n} whose {w} is {v}."]),
        f"SELECT COUNT(*) AS <n> FROM {t.name} WHERE {c.name} = '{v}'",
        "filtered_count",
        t.name,
    )
    add(
        P(
            [
                f"How many {n} have a non-NULL {w} other than {v}?",
                f"Count {n} whose {w} is set (not NULL) and is not {v}.",
            ]
        ),
        f"SELECT COUNT(*) AS <n> FROM {t.name} WHERE {c.name} <> '{v}'",
        "negation",
        t.name,
    )
    if len(c.enum_values) >= 3:
        a, b = c.enum_values[:2]
        add(
            P(
                [
                    f"How many {n} have {w} other than {a} or {b}?",
                    f"Count {n} with {w} neither {a} nor {b}.",
                ]
            ),
            f"SELECT COUNT(*) AS <n> FROM {t.name} WHERE {c.name} NOT IN ('{a}', '{b}')",
            "negation",
            t.name,
        )
        add(
            P([f"How many {n} have {w} {a} or {b}?", f"Count {n} with {w} {a} or {b}."]),
            f"SELECT COUNT(*) AS <n> FROM {t.name} WHERE {c.name} IN ('{a}', '{b}')",
            "multi_filter",
            t.name,
        )
    add(
        P([f"What are the possible {w} values of {n}?", f"List the distinct {w} of {n}."]),
        f"SELECT DISTINCT {c.name} FROM {t.name} WHERE {c.name} IS NOT NULL ORDER BY 1",
        "distinct_values",
        t.name,
    )
    add(
        P([f"How many different {w} values do {n} have?", f"Number of distinct {w} in {n}."]),
        f"SELECT COUNT(DISTINCT {c.name}) AS <n> FROM {t.name}",
        "distinct_count",
        t.name,
    )
    add(
        P(
            [
                f"What are the 3 most common {w} among {n}, with counts?",
                f"Top 3 {w} of {n} by count.",
            ]
        ),
        f"SELECT {c.name}, COUNT(*) AS <n> FROM {t.name} WHERE {c.name} IS NOT NULL "
        f"GROUP BY {c.name} ORDER BY <n> DESC, {c.name} ASC LIMIT 3",
        "group_count",
        t.name,
    )
    for m in _measures(ctx, t):
        expr, unit = _value_expr(m)
        mw, sfx = ctx.words(m.name), (f" in {unit}" if unit else "")
        for fn, word in (("SUM", "total"), ("AVG", "average")):
            add(
                P(
                    [
                        f"What is the {word} {mw} of {n} for each {w}{sfx}?",
                        f"{word.capitalize()} {mw} per {w} across {n}{sfx}.",
                    ]
                ),
                f"SELECT {c.name}, ROUND({fn}({expr}), 2) AS {word} FROM {t.name} "
                f"WHERE {c.name} IS NOT NULL GROUP BY {c.name} ORDER BY {c.name}",
                "group_agg",
                t.name,
            )
        add(
            P(
                [
                    f"What is the total {mw} of {n} with {w} {v}{sfx}?",
                    f"Sum {mw} for {n} where {w} is {v}{sfx}.",
                ]
            ),
            f"SELECT ROUND(SUM({expr}), 2) AS total FROM {t.name} WHERE {c.name} = '{v}'",
            "multi_filter",
            t.name,
        )
        add(
            P(
                [
                    f"How many {n} with {w} {v} have above-average {mw}{sfx}?",
                    f"Count {n} where {w} is {v} and {mw}{sfx} is above the overall average.",
                ]
            ),
            f"SELECT COUNT(*) AS <n> FROM {t.name} WHERE {c.name} = '{v}' "
            f"AND {expr_of(m)} > (SELECT AVG({expr_of(m)}) FROM {t.name})",
            "multi_filter",
            t.name,
        )
    for ts in _times(ctx, t):
        tw, days = ctx.words(ts.name), ctx.rng.choice(_WINDOWS)
        add(
            P(
                [
                    f"How many {n} with {w} {v} have {_a(tw)} in the last {days} days?",
                    f"Count {n} where {w} is {v} and {tw} is within the past {days} days.",
                ]
            ),
            f"SELECT COUNT(*) AS <n> FROM {t.name} WHERE {c.name} = '{v}' "
            f"AND {ts.name} >= {ctx.pin} - INTERVAL '{days} days' AND {ts.name} <= {ctx.pin}",
            "multi_filter",
            t.name,
        )
    for c2 in _enums(ctx, t):
        if c2.name <= c.name:
            continue
        w2, v2 = ctx.words(c2.name), ctx.rng.choice(c2.enum_values)
        for op in ("AND", "OR"):
            add(
                P(
                    [
                        f"How many {n} have {w} {v} {op.lower()} {w2} {v2}?",
                        f"Count {n} where {w} is {v} {op.lower()} {w2} is {v2}.",
                    ]
                ),
                f"SELECT COUNT(*) AS <n> FROM {t.name} "
                f"WHERE {c.name} = '{v}' {op} {c2.name} = '{v2}'",
                "multi_filter",
                t.name,
            )


def _extra_table(ctx: _Ctx, t: TableInfo) -> None:
    """Structural variants (shapes differ, since literals do not count): distinct count, max/min,
    negation, two-condition filters, grouped aggregates, bounded time windows."""
    n = ctx.noun(t.name)
    P, add = ctx.phrase, ctx.add
    pk = _pk(ctx, t)
    skip = _fk_cols(t)
    for c in _enums(ctx, t):
        for v in c.enum_values:  # every value, so each one appears in training data
            _extra_enum(ctx, t, c, v)
    for m in _measures(ctx, t):
        expr, unit = _value_expr(m)
        mw, sfx = ctx.words(m.name), (f" in {unit}" if unit else "")
        for fn, word in (("MAX", "highest"), ("MIN", "lowest")):
            add(
                P(
                    [
                        f"What is the {word} {mw} among {n}{sfx}?",
                        f"{word.capitalize()} {mw} of {n}{sfx}.",
                    ]
                ),
                f"SELECT {fn}({expr}) AS {word} FROM {t.name}",
                "max_min",
                t.name,
            )
        add(
            P(
                [
                    f"How many {n} have above-average {mw}{sfx}?",
                    f"Count {n} with {mw}{sfx} above the average.",
                ]
            ),
            f"SELECT COUNT(*) AS <n> FROM {t.name} "
            f"WHERE {expr_of(m)} > (SELECT AVG({expr_of(m)}) FROM {t.name})",
            "multi_filter",
            t.name,
        )
        if pk:
            k = ctx.rng.choice((3, 5, 10))
            add(
                P([f"Which {k} {n} have the lowest {mw}{sfx}?", f"Bottom {k} {n} by {mw}."]),
                f"SELECT {pk}, {_sel(expr, mw.replace(' ', '_'))} FROM {t.name} "
                f"WHERE {m.name} IS NOT NULL ORDER BY {m.name} ASC, {pk} ASC LIMIT {k}",
                "top_n",
                t.name,
            )
        for ts in _times(ctx, t):
            tw, days = ctx.words(ts.name), ctx.rng.choice(_WINDOWS)
            add(
                P([f"What is the total {mw} of {n} with {_a(tw)} in the last {days} days{sfx}?"]),
                f"SELECT ROUND(SUM({expr}), 2) AS total FROM {t.name} "
                f"WHERE {ts.name} >= {ctx.pin} - INTERVAL '{days} days' "
                f"AND {ts.name} <= {ctx.pin}",
                "sum",
                t.name,
            )
    for c in ctx.ok_cols(t):
        if c.name in skip or c.name in t.primary_key or c.name == "id":
            continue
        w = ctx.words(c.name)
        if c.data_type == "boolean":
            adj = w[3:] if w.startswith("is ") else w
            add(
                P([f"How many {n} are {adj}?", f"Count the {n} that are {adj}."]),
                f"SELECT COUNT(*) AS <n> FROM {t.name} WHERE {c.name} = TRUE",
                "boolean_filter",
                t.name,
            )
            add(
                P([f"How many {n} are not {adj}?", f"Count the {n} that are not {adj}."]),
                f"SELECT COUNT(*) AS <n> FROM {t.name} WHERE {c.name} = FALSE",
                "boolean_filter",
                t.name,
            )
        if c.nullable:
            add(
                P([f"How many {n} have no {w}?", f"Count {n} where {w} is missing."]),
                f"SELECT COUNT(*) AS <n> FROM {t.name} WHERE {c.name} IS NULL",
                "negation",
                t.name,
            )
        if c.data_type in ("text", "character varying", "integer", "bigint"):
            add(
                P(
                    [
                        f"How many different {w} values are there in {n}?",
                        f"Count distinct {w} of {n}.",
                    ]
                ),
                f"SELECT COUNT(DISTINCT {c.name}) AS <n> FROM {t.name}",
                "distinct_count",
                t.name,
            )
    for fkc in sorted(skip):
        if ctx.pii(t.name, fkc):
            continue
        w = ctx.words(fkc)
        add(
            P([f"How many distinct {w} appear in {n}?", f"Number of different {w} among {n}."]),
            f"SELECT COUNT(DISTINCT {fkc}) AS <n> FROM {t.name}",
            "distinct_count",
            t.name,
        )
    for ts in _times(ctx, t):
        w, days, col = ctx.words(ts.name), ctx.rng.choice(_WINDOWS), ts.name
        month = f"date_trunc('month', {ctx.pin})"
        add(
            P(
                [
                    f"How many {n} have {_a(w)} older than {days} days?",
                    f"Count {n} with {w} before the last {days} days.",
                ]
            ),
            f"SELECT COUNT(*) AS <n> FROM {t.name} "
            f"WHERE {col} < {ctx.pin} - INTERVAL '{days} days'",
            "time_window",
            t.name,
        )
        add(
            P(
                [
                    f"How many {n} have {_a(w)} this month?",
                    f"Count {n} with {w} in the current calendar month.",
                ]
            ),
            f"SELECT COUNT(*) AS <n> FROM {t.name} WHERE {col} >= {month} "
            f"AND {col} < {month} + INTERVAL '1 month'",
            "time_window",
            t.name,
        )
        add(
            P([f"When was the most recent {w} among {n}?", f"What is the latest {w} of {n}?"]),
            f"SELECT MAX({col}) AS latest FROM {t.name}",
            "max_min",
            t.name,
        )
        add(
            P([f"When was the earliest {w} among {n}?", f"What is the first {w} of {n}?"]),
            f"SELECT MIN({col}) AS earliest FROM {t.name}",
            "max_min",
            t.name,
        )
        add(
            P(
                [
                    f"Show the number of {n} by {w} for the 12 most recent months.",
                    f"Monthly count of {n} by {w}, latest 12 months.",
                ]
            ),
            f"SELECT to_char(date_trunc('month', {col}), 'YYYY-MM') AS month, COUNT(*) AS <n> "
            f"FROM {t.name} WHERE {col} IS NOT NULL GROUP BY 1 ORDER BY 1 DESC LIMIT 12",
            "month_bucket",
            t.name,
        )
        add(
            P([f"How many {n} per year by {w}?", f"Yearly count of {n} based on {w}."]),
            f"SELECT EXTRACT(YEAR FROM {col})::int AS year, COUNT(*) AS <n> FROM {t.name} "
            f"WHERE {col} IS NOT NULL GROUP BY 1 ORDER BY 1",
            "month_bucket",
            t.name,
        )


def _extra_joins(ctx: _Ctx, t: TableInfo) -> None:
    n = ctx.noun(t.name)
    P, add = ctx.phrase, ctx.add
    for fk in _single_fks(t):
        if fk.ref_table == t.name or fk.ref_table not in ctx.schema.table_names:
            continue
        if ctx.pii(t.name, fk.columns[0]):
            continue
        parent = ctx.schema.table(fk.ref_table)
        pn, fkc, rc = ctx.noun(parent.name), fk.columns[0], fk.ref_columns[0]
        lab = _label(ctx, parent) or _pk(ctx, parent) or rc
        for c in _enums(ctx, t):
            v, w = ctx.rng.choice(c.enum_values), ctx.words(c.name)
            add(
                P(
                    [
                        f"How many {pn} have at least one {singular(n)} with {w} {v}?",
                        f"Count {pn} that have {_a(singular(n))} whose {w} is {v}.",
                    ]
                ),
                f"SELECT COUNT(*) AS <n> FROM {parent.name} <p> WHERE EXISTS (SELECT 1 FROM "
                f"{t.name} <c> WHERE <c>.{fkc} = <p>.{rc} AND <c>.{c.name} = '{v}')",
                "exists_filter",
                parent.name,
                t.name,
            )
            add(
                P(
                    [
                        f"Which {pn} have the most {n} with {w} {v}? Top 5.",
                        f"Top 5 {pn} by number of {n} where {w} is {v}.",
                    ]
                ),
                f"SELECT <p>.{lab}, COUNT(*) AS <n> FROM {t.name} <c> JOIN {parent.name} <p> "
                f"ON <c>.{fkc} = <p>.{rc} WHERE <c>.{c.name} = '{v}' "
                f"GROUP BY <p>.{lab}, <p>.{rc} ORDER BY <n> DESC, <p>.{lab} ASC LIMIT 5",
                "fk_join",
                t.name,
                parent.name,
            )
        add(
            P([f"Top 10 {pn} by number of {n}, with counts.", f"Which 10 {pn} have the most {n}?"]),
            f"SELECT <p>.{lab}, COUNT(*) AS <n> FROM {t.name} <c> JOIN {parent.name} <p> "
            f"ON <c>.{fkc} = <p>.{rc} GROUP BY <p>.{lab}, <p>.{rc} "
            f"ORDER BY <n> DESC, <p>.{lab} ASC LIMIT 10",
            "fk_join",
            t.name,
            parent.name,
        )
        add(
            P(
                [
                    f"Which 10 {pn} have more than 1 {n}? Show only ids.",
                    f"Top 10 {pn} ids by {n} count, only those with over 1 {n}.",
                ]
            ),
            f"SELECT {fkc}, COUNT(*) AS <n> FROM {t.name} WHERE {fkc} IS NOT NULL "
            f"GROUP BY {fkc} HAVING COUNT(*) > 1 ORDER BY <n> DESC, {fkc} ASC LIMIT 10",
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
            glab = _label(ctx, gp) or _pk(ctx, gp) or fk2.ref_columns[0]
            gn, gcol, grc = ctx.noun(gp.name), fk2.columns[0], fk2.ref_columns[0]
            base = (
                f"FROM {t.name} <c> JOIN {parent.name} <p> ON <c>.{fkc} = <p>.{rc} "
                f"JOIN {gp.name} <g> ON <p>.{gcol} = <g>.{grc}"
            )
            tabs = (t.name, parent.name, gp.name)
            add(
                P(
                    [
                        f"Top 10 {gn} by number of {n} (via {pn}).",
                        f"Which 10 {gn} have the most {n} through their {pn}?",
                    ]
                ),
                f"SELECT <g>.{glab}, COUNT(*) AS <n> {base} GROUP BY <g>.{glab}, <g>.{grc} "
                f"ORDER BY <n> DESC, <g>.{glab} ASC LIMIT 10",
                "two_hop_join",
                *tabs,
            )
            add(
                P(
                    [
                        f"How many {gn} have at least one {singular(n)} through their {pn}?",
                        f"Count {gn} that have {_a(singular(n))} via {pn}.",
                    ]
                ),
                f"SELECT COUNT(DISTINCT <g>.{grc}) AS <n> {base}",
                "two_hop_join",
                *tabs,
            )
            for c in _enums(ctx, t)[:2]:
                v, w = ctx.rng.choice(c.enum_values), ctx.words(c.name)
                add(
                    P(
                        [
                            f"Top 5 {gn} by number of {n} with {w} {v} (via {pn}).",
                            f"Which 5 {gn} have the most {w} {v} {n} through their {pn}?",
                        ]
                    ),
                    f"SELECT <g>.{glab}, COUNT(*) AS <n> {base} WHERE <c>.{c.name} = '{v}' "
                    f"GROUP BY <g>.{glab}, <g>.{grc} ORDER BY <n> DESC, <g>.{glab} ASC LIMIT 5",
                    "two_hop_join",
                    *tabs,
                )
            for m in _measures(ctx, t)[:2]:
                _, unit = _value_expr(m)
                mw = ctx.words(m.name) + (f" in {unit}" if unit else "")
                expr = f"<c>.{m.name} / 100.0" if unit else f"<c>.{m.name}"
                add(
                    P(
                        [
                            f"Top 5 {gn} by total {mw} of {n} via {pn}.",
                            f"Which 5 {gn} have the highest total {mw} across {n} via {pn}?",
                        ]
                    ),
                    f"SELECT <g>.{glab}, ROUND(SUM({expr}), 2) AS total {base} "
                    f"GROUP BY <g>.{glab}, <g>.{grc} ORDER BY total DESC, <g>.{glab} ASC LIMIT 5",
                    "two_hop_join",
                    *tabs,
                )


# Module-level SQL blocks below write this placeholder where the reference date goes; _pinned()
# swaps it for the profile's date when a pattern is added.
_PN = "<PIN>"
_METRIC_VARIANTS: dict[str, tuple[tuple[str, str], ...]] = {
    "mrr": (
        (
            "What is our monthly recurring revenue by plan tier? Show plan_tier and mrr_dollars.",
            "SELECT plan_tier, SUM(mrr_cents) / 100.0 AS mrr_dollars FROM subscriptions "
            "WHERE status IN ('active', 'past_due') GROUP BY plan_tier ORDER BY plan_tier",
        ),
    ),
    "active_customers": (
        (
            "Count active customers per plan tier, as active_customers.",
            "SELECT plan_tier, COUNT(DISTINCT org_id) AS active_customers FROM subscriptions "
            "WHERE status = 'active' GROUP BY plan_tier ORDER BY plan_tier",
        ),
    ),
    "revenue_total": (
        (
            "Show revenue in dollars for each of the 12 most recent months, as revenue_dollars.",
            "SELECT to_char(date_trunc('month', paid_at), 'YYYY-MM') AS month, "
            "SUM(amount_cents) / 100.0 AS revenue_dollars FROM payments "
            f"WHERE status = 'succeeded' AND paid_at IS NOT NULL AND paid_at <= {_PN} "
            "GROUP BY 1 ORDER BY 1 DESC LIMIT 12",
        ),
    ),
    "churned_customers": (
        (
            "Compare churned customers over the last 7 days and the last 30 days, as two columns.",
            "SELECT COUNT(DISTINCT org_id) FILTER (WHERE canceled_at > "
            f"{_PN} - INTERVAL '7 days') AS last_7_days, COUNT(DISTINCT org_id) FILTER "
            f"(WHERE canceled_at > {_PN} - INTERVAL '30 days') AS last_30_days FROM subscriptions "
            f"WHERE status = 'canceled' AND canceled_at <= {_PN}",
        ),
    ),
    "open_tickets": (
        (
            "Count open tickets per category, showing category and open_tickets.",
            "SELECT category, COUNT(*) AS open_tickets FROM support_tickets "
            "WHERE status IN ('open', 'pending') GROUP BY category ORDER BY open_tickets DESC, "
            "category ASC",
        ),
    ),
}


_MORE_VARIANTS: dict[str, tuple[tuple[str, str], ...]] = {
    "mrr": (
        (
            "Show the 3 plan tiers with the highest MRR, as plan_tier and mrr_dollars.",
            "SELECT plan_tier, SUM(mrr_cents) / 100.0 AS mrr_dollars FROM subscriptions "
            "WHERE status IN ('active', 'past_due') GROUP BY plan_tier "
            "ORDER BY mrr_dollars DESC, plan_tier ASC LIMIT 3",
        ),
    ),
    "churned_customers": (
        (
            "Churned customers per plan tier in the last 30 days, as plan_tier and "
            "churned_customers.",
            "SELECT plan_tier, COUNT(DISTINCT org_id) AS churned_customers FROM subscriptions "
            f"WHERE status = 'canceled' AND canceled_at > {_PN} - INTERVAL '30 days' "
            f"AND canceled_at <= {_PN} GROUP BY plan_tier "
            "ORDER BY churned_customers DESC, plan_tier ASC",
        ),
    ),
    "revenue_total": (
        (
            "Show the 5 months with the highest revenue, as month and revenue_dollars.",
            "SELECT to_char(date_trunc('month', paid_at), 'YYYY-MM') AS month, "
            "SUM(amount_cents) / 100.0 AS revenue_dollars FROM payments "
            f"WHERE status = 'succeeded' AND paid_at IS NOT NULL AND paid_at <= {_PN} "
            "GROUP BY 1 ORDER BY revenue_dollars DESC, month ASC LIMIT 5",
        ),
    ),
    "active_users": (
        (
            "Compare active users over the last 7 days and the last 30 days, as active_7d "
            "and active_30d.",
            "SELECT COUNT(DISTINCT user_id) FILTER (WHERE occurred_at > "
            f"{_PN} - INTERVAL '7 days' AND occurred_at <= {_PN}) AS active_7d, "
            "COUNT(DISTINCT user_id) FILTER (WHERE occurred_at > "
            f"{_PN} - INTERVAL '30 days' AND occurred_at <= {_PN}) AS active_30d "
            f"FROM login_events WHERE success AND occurred_at <= {_PN}",
        ),
    ),
    "open_tickets": (
        (
            "Count open tickets per priority, as priority and open_tickets.",
            "SELECT priority, COUNT(*) AS open_tickets FROM support_tickets "
            "WHERE status IN ('open', 'pending') GROUP BY priority "
            "ORDER BY open_tickets DESC, priority ASC",
        ),
    ),
}


def _pinned(sql: str, ctx: _Ctx) -> str:
    """Fill the reference-date placeholder of a module-level SQL block."""
    return sql.replace(_PN, ctx.pin)


def _metric_patterns(ctx: _Ctx) -> None:
    """Questions for dictionary metrics; SQL is the rendered metric (parameter variants too)."""
    from t2sql.core.metric_render import render_metric_sql

    if ctx.dictionary is None:
        return
    for name, metric in sorted(ctx.dictionary.metrics.items()):
        words = name.replace("_", " ")
        desc = metric.description.rstrip(".")
        sql = render_metric_sql(metric, ctx.pin_dt)
        for q in (f"What is our {words}?", f"Report the {words}.", f"{desc[0].lower()}{desc[1:]}?"):
            ctx.add(q, sql, "metric")
        for vq, vsql in _METRIC_VARIANTS.get(name, ()) + _MORE_VARIANTS.get(name, ()):
            ctx.add(vq, _pinned(vsql, ctx), "metric")
        for pname, param in metric.parameters.items():
            for alt in (7, 14, 60, 90):
                if alt != param.default:
                    ctx.add(
                        f"{words.capitalize()} over the last {alt} days?",
                        render_metric_sql(metric, ctx.pin_dt, **{pname: alt}),
                        "metric",
                    )


def _where(clauses: list[str]) -> str:
    return f" WHERE {' AND '.join(clauses)}" if clauses else ""


def _join_mix(ctx: _Ctx, t: TableInfo) -> None:
    """Join shapes the first generator lacked: aggregate per group, filter on the joined table,
    HAVING, ORDER BY + LIMIT, LEFT JOIN anti-join, COUNT(DISTINCT), 3-table chains with a
    grandparent filter and time-window joins. Priority children get every kind; others get two.
    Questions state the scope (successful/paid), NULL handling and tie rule."""
    n = ctx.noun(t.name)
    P, add = ctx.phrase, ctx.add
    priority = t.name in _PRIORITY_CHILDREN
    pk = _pk(ctx, t)
    scope = _SCOPE.get(t.name)
    scope_clause, sw = "", ""
    if scope and any(c.name == scope[0] for c in t.columns):
        scope_clause = f"<c>.{scope[0]} = '{scope[1]}'"
        sw = scope[2] + " "
    ms = [m for m in _measures(ctx, t) if "mrr" not in m.name]
    for fk in _single_fks(t):
        if fk.ref_table == t.name or fk.ref_table not in ctx.schema.table_names:
            continue
        if ctx.pii(t.name, fk.columns[0]):
            continue
        parent = ctx.schema.table(fk.ref_table)
        pn, fkc, rc = ctx.noun(parent.name), fk.columns[0], fk.ref_columns[0]
        lab = _label(ctx, parent) or _pk(ctx, parent) or rc
        frm = f"FROM {t.name} <c> JOIN {parent.name} <p> ON <c>.{fkc} = <p>.{rc}"
        base_where = [scope_clause] if scope_clause else []
        for m in ms[: 2 if priority else 1]:
            _, unit = _value_expr(m)
            expr = f"<c>.{m.name} / 100.0" if unit else f"<c>.{m.name}"
            mw, sfx = ctx.words(m.name), (f" in {unit}" if unit else "")
            k = P([5, 10])
            add(
                P(
                    [
                        f"Top {k} {pn} by total {mw}{sfx} of {sw}{n}; NULL {mw} values are "
                        f"ignored, ties by {lab}."
                    ]
                ),
                f"SELECT <p>.{lab}, ROUND(SUM({expr}), 2) AS <v> {frm}{_where(base_where)} "
                f"GROUP BY <p>.{lab}, <p>.{rc} ORDER BY <v> DESC NULLS LAST, <p>.{lab} ASC "
                f"LIMIT {k}",
                "join_top_n",
                t.name,
                parent.name,
            )
            add(
                P(
                    [
                        f"For each {singular(pn)}, the average {mw}{sfx} of {sw}{n}; "
                        "NULL values are skipped. "
                        f"Show {lab} and <a>, highest first, top 20."
                    ]
                ),
                f"SELECT <p>.{lab}, ROUND(AVG({expr}), 2) AS <a> {frm}{_where(base_where)} "
                f"GROUP BY <p>.{lab}, <p>.{rc} ORDER BY <a> DESC NULLS LAST, <p>.{lab} ASC "
                "LIMIT 20",
                "join_agg",
                t.name,
                parent.name,
            )
        for pe in _enums(ctx, parent)[: None if priority else 1]:
            v = ctx.rng.choice(pe.enum_values)
            pw = ctx.words(pe.name)
            add(
                P(
                    [
                        f"How many {sw}{n} belong to {_a(singular(pn))} whose {pw} is {v}?",
                        f"Count {sw}{n} linked to {pn} with {pw} {v}.",
                    ]
                ),
                f"SELECT COUNT(*) AS <n> {frm}" + _where(base_where + [f"<p>.{pe.name} = '{v}'"]),
                "join_filter_parent",
                t.name,
                parent.name,
            )
        if not priority:
            continue
        k = P([2, 3, 5])
        add(
            P(
                [
                    f"Which {pn} have at least {k} {sw}{n}? Show the first 20 by {lab}, with "
                    "the count as <n>."
                ]
            ),
            f"SELECT <p>.{lab}, COUNT(*) AS <n> {frm}{_where(base_where)} "
            f"GROUP BY <p>.{lab}, <p>.{rc} HAVING COUNT(*) >= {k} "
            f"ORDER BY <p>.{lab} ASC LIMIT 20",
            "join_having",
            t.name,
            parent.name,
        )
        if pk:
            add(
                P(
                    [
                        f"How many {pn} have zero {n} rows at all? Count every "
                        f"{singular(pn)}, including ones with no match."
                    ]
                ),
                f"SELECT COUNT(*) AS <n> FROM {parent.name} <p> LEFT JOIN {t.name} <c> "
                f"ON <c>.{fkc} = <p>.{rc} WHERE <c>.{pk} IS NULL",
                "join_left_anti",
                t.name,
                parent.name,
            )
        for ec in _enums(ctx, t)[:1]:
            ew = ctx.words(ec.name)
            add(
                P(
                    [
                        f"For each {pn}, how many different {ew} values do its {sw}{n} have? "
                        f"Show {lab} and <n>, most first, ties by {lab}, top 10."
                    ]
                ),
                f"SELECT <p>.{lab}, COUNT(DISTINCT <c>.{ec.name}) AS <n> {frm}"
                f"{_where(base_where)} GROUP BY <p>.{lab}, <p>.{rc} "
                f"ORDER BY <n> DESC, <p>.{lab} ASC LIMIT 10",
                "join_distinct",
                t.name,
                parent.name,
            )
        add(
            P(
                [
                    f"How many different {pn} have at least one {sw}{n}?",
                    f"Count the {pn} that have any {sw}{n}, each {singular(pn)} once.",
                ]
            ),
            f"SELECT COUNT(DISTINCT <p>.{rc}) AS <n> {frm}{_where(base_where)}",
            "join_distinct",
            t.name,
            parent.name,
        )
        for fk2 in _single_fks(parent):
            if fk2.ref_table in (t.name, parent.name):
                continue
            if fk2.ref_table not in ctx.schema.table_names:
                continue
            gp = ctx.schema.table(fk2.ref_table)
            gcol, grc = fk2.columns[0], fk2.ref_columns[0]
            for ge in _enums(ctx, gp)[:1]:
                gv = ctx.rng.choice(ge.enum_values)
                add(
                    P(
                        [
                            f"How many {sw}{n} come through a {singular(pn)} whose "
                            f"{ctx.words(ge.name)} is {gv}?"
                        ]
                    ),
                    f"SELECT COUNT(*) AS <n> {frm} JOIN {gp.name} <g> "
                    f"ON <p>.{gcol} = <g>.{grc}" + _where(base_where + [f"<g>.{ge.name} = '{gv}'"]),
                    "join_chain_filter",
                    t.name,
                    parent.name,
                    gp.name,
                )
        for fk2 in _single_fks(parent):
            if fk2.ref_table in (t.name, parent.name):
                continue
            if fk2.ref_table not in ctx.schema.table_names:
                continue
            gp = ctx.schema.table(fk2.ref_table)
            grc, gcol = fk2.ref_columns[0], fk2.columns[0]
            glab = _label(ctx, gp) or _pk(ctx, gp) or grc
            gn = ctx.noun(gp.name)
            chain = f"{frm} JOIN {gp.name} <g> ON <p>.{gcol} = <g>.{grc}"
            tabs = (t.name, parent.name, gp.name)
            add(
                P(
                    [
                        f"For each {gn}, how many {sw}{n} come through its {pn}? Show "
                        f"{glab} and <n>, most first, ties by {glab}, top 10."
                    ]
                ),
                f"SELECT <g>.{glab}, COUNT(*) AS <n> {chain}{_where(base_where)} "
                f"GROUP BY <g>.{glab}, <g>.{grc} ORDER BY <n> DESC, <g>.{glab} ASC LIMIT 10",
                "join_chain_count",
                *tabs,
            )
            if ms:
                _, unit = _value_expr(ms[0])
                expr = f"<c>.{ms[0].name} / 100.0" if unit else f"<c>.{ms[0].name}"
                mw, sfx = ctx.words(ms[0].name), (f" in {unit}" if unit else "")
                add(
                    P(
                        [
                            f"Top 5 {gn} by total {mw}{sfx} of {sw}{n} through their {pn}; NULL "
                            f"values are ignored, ties by {glab}."
                        ]
                    ),
                    f"SELECT <g>.{glab}, ROUND(SUM({expr}), 2) AS <v> {chain}"
                    f"{_where(base_where)} GROUP BY <g>.{glab}, <g>.{grc} "
                    f"ORDER BY <v> DESC NULLS LAST, <g>.{glab} ASC LIMIT 5",
                    "join_chain_sum",
                    *tabs,
                )
            add(
                P(
                    [
                        f"How many {gn} have at least one {sw}{n} through their {pn}? Count "
                        "each one once."
                    ]
                ),
                f"SELECT COUNT(DISTINCT <g>.{grc}) AS <n> {chain}{_where(base_where)}",
                "join_chain_distinct",
                *tabs,
            )
        for ts in _times(ctx, t)[:1]:
            days, tw = P(_WINDOWS), ctx.words(ts.name)
            window = [
                f"<c>.{ts.name} >= {ctx.pin} - INTERVAL '{days} days'",
                f"<c>.{ts.name} <= {ctx.pin}",
            ]
            add(
                P(
                    [
                        f"Top 10 {pn} by number of {sw}{n} with {_a(tw)} in the last {days} "
                        f"days; ties by {lab}."
                    ]
                ),
                f"SELECT <p>.{lab}, COUNT(*) AS <n> {frm}"
                + _where(base_where + window)
                + f" GROUP BY <p>.{lab}, <p>.{rc} ORDER BY <n> DESC, <p>.{lab} ASC LIMIT 10",
                "join_time_window",
                t.name,
                parent.name,
            )


_CHAIN_ALIASES = ("<c>", "<p>", "<g>", "<h>")
# Question words that ask for an ordering: only these keep a DESC sort (see _fill).
_ORDER_WORDS = re.compile(
    r"\b(most|highest|largest|top|first|descending|biggest|latest|newest|rank|ranked|sorted|"
    r"fewest|lowest)\b",
    re.IGNORECASE,
)
_BUSINESS_JOINS = (
    (
        "Top 10 organizations by MRR (monthly recurring revenue: active and past_due "
        "subscriptions only; trialing and canceled excluded), ties by name, as name and "
        "mrr_dollars.",
        "SELECT o.name, ROUND(SUM(s.mrr_cents) / 100.0, 2) AS mrr_dollars FROM subscriptions s "
        "JOIN organizations o ON s.org_id = o.id WHERE s.status IN ('active', 'past_due') "
        "GROUP BY o.name, o.id ORDER BY mrr_dollars DESC NULLS LAST, o.name ASC LIMIT 10",
        ("subscriptions", "organizations"),
    ),
    (
        "MRR by industry, counting only active and past_due subscriptions; show industry and "
        "mrr_dollars, ties by industry.",
        "SELECT o.industry, ROUND(SUM(s.mrr_cents) / 100.0, 2) AS mrr_dollars FROM subscriptions s "
        "JOIN organizations o ON s.org_id = o.id WHERE s.status IN ('active', 'past_due') "
        "GROUP BY o.industry ORDER BY mrr_dollars DESC NULLS LAST, o.industry ASC",
        ("subscriptions", "organizations"),
    ),
    (
        "How many customers are active? A customer is an organization with at least one "
        "subscription whose status is exactly active (past_due does not count).",
        "SELECT COUNT(DISTINCT o.id) AS active_customers FROM subscriptions s "
        "JOIN organizations o ON s.org_id = o.id WHERE s.status = 'active'",
        ("subscriptions", "organizations"),
    ),
    (
        "Top 5 organizations by revenue in dollars: succeeded payments on their orders only "
        "(failed and refunded payments excluded), ties by name.",
        "SELECT g.name, ROUND(SUM(p.amount_cents) / 100.0, 2) AS revenue_dollars FROM payments p "
        "JOIN orders o ON p.order_id = o.id JOIN organizations g ON o.org_id = g.id "
        "WHERE p.status = 'succeeded' GROUP BY g.name, g.id "
        "ORDER BY revenue_dollars DESC NULLS LAST, g.name ASC LIMIT 5",
        ("payments", "orders", "organizations"),
    ),
    (
        "Revenue in dollars per organization from succeeded payments on invoices (payments "
        "that failed or were refunded are excluded); show name and revenue_dollars, ties by name.",
        "SELECT g.name, ROUND(SUM(p.amount_cents) / 100.0, 2) AS revenue_dollars FROM payments p "
        "JOIN invoices i ON p.invoice_id = i.id JOIN subscriptions s ON i.subscription_id = s.id "
        "JOIN organizations g ON s.org_id = g.id WHERE p.status = 'succeeded' "
        "GROUP BY g.name, g.id ORDER BY revenue_dollars DESC NULLS LAST, g.name ASC LIMIT 10",
        ("payments", "invoices", "subscriptions", "organizations"),
    ),
    (
        "Top 10 organizations by open tickets, where open tickets means status open or pending; "
        "ties by name. Show name and open_tickets.",
        "SELECT g.name, COUNT(*) AS open_tickets FROM support_tickets t "
        "JOIN organizations g ON t.org_id = g.id WHERE t.status IN ('open', 'pending') "
        "GROUP BY g.name, g.id ORDER BY open_tickets DESC, g.name ASC LIMIT 10",
        ("support_tickets", "organizations"),
    ),
    (
        "Open tickets (status open or pending) per support agent id, as agent_id and "
        "open_tickets; agents with no open ticket are left out.",
        "SELECT a.id AS agent_id, COUNT(*) AS open_tickets FROM support_tickets t "
        "JOIN support_agents a ON t.assigned_agent_id = a.id "
        "WHERE t.status IN ('open', 'pending') GROUP BY a.id "
        "ORDER BY open_tickets DESC, a.id ASC",
        ("support_tickets", "support_agents"),
    ),
)


def _fk_paths(ctx: _Ctx, start: TableInfo, max_depth: int) -> list[tuple]:
    """FK chains from `start` upward: each step is (from_table, fk_col, to_table, ref_col)."""
    paths: list[tuple] = []

    def go(path: list, cur: TableInfo, visited: frozenset) -> None:
        if path:
            paths.append(tuple(path))
        if len(path) >= max_depth:
            return
        for fk in _single_fks(cur):
            ref = fk.ref_table
            if ref in visited or ref not in ctx.schema.table_names:
                continue
            if ctx.pii(cur.name, fk.columns[0]):
                continue
            step = (cur.name, fk.columns[0], ref, fk.ref_columns[0])
            go(path + [step], ctx.schema.table(ref), visited | {ref})

    go([], start, frozenset({start.name}))
    return paths


def _chain_block(ctx: _Ctx, t: TableInfo) -> None:
    """Joins over 2-4 tables along FK paths: counts, filters on two tables, HAVING with tie rule,
    sums, ratios and distinct counts. Priority children walk 3 hops, others 2."""
    P, add = ctx.phrase, ctx.add
    priority = t.name in _PRIORITY_CHILDREN
    scope = _SCOPE.get(t.name)
    scope_clause, sw = "", ""
    if scope and any(c.name == scope[0] for c in t.columns):
        scope_clause = f"<c>.{scope[0]} = '{scope[1]}'"
        sw = scope[2] + " "
    base_where = [scope_clause] if scope_clause else []
    child_enums = _enums(ctx, t)
    ms = [m for m in _measures(ctx, t) if "mrr" not in m.name]
    pk = _pk(ctx, t)
    for path in _fk_paths(ctx, t, 3 if priority else 2):
        aliases = _CHAIN_ALIASES[: len(path) + 1]
        frm = f"FROM {path[0][0]} <c>"
        for i, (_ft, fc, tt, rc) in enumerate(path):
            frm += f" JOIN {tt} {aliases[i + 1]} ON {aliases[i]}.{fc} = {aliases[i + 1]}.{rc}"
        term = ctx.schema.table(path[-1][2])
        last = aliases[-1]
        tlab = _label(ctx, term) or _pk(ctx, term) or path[-1][3]
        tkey = path[-1][3]
        tables = tuple([t.name] + [p[2] for p in path])
        tn = ctx.noun(term.name)
        sn = ctx.noun(t.name)
        term_enums = _enums(ctx, term)
        for te, tv in [(e, v) for e in term_enums[:2] for v in e.enum_values]:
            tw = ctx.words(te.name)
            clause = f"{last}.{te.name} = '{tv}'"
            add(
                P([f"How many {sw}{sn} have {_a(singular(tn))} whose {tw} is {tv}?",
                   f"Count {sw}{sn} reached through {tn} with {tw} {tv}."]),
                f"SELECT COUNT(*) AS <n> {frm}{_where(base_where + [clause])}",
                "chain_filter", *tables,
            )  # fmt: skip
            add(
                P([f"Show the first 10 {tn} by {tlab} that have {sw}{sn} where {tw} is {tv}, "
                   f"with the count as <n>; ties by {tlab}."]),
                f"SELECT {last}.{tlab}, COUNT(*) AS <n> {frm}"
                f"{_where(base_where + [clause])} GROUP BY {last}.{tlab}, {last}.{tkey} "
                f"ORDER BY {last}.{tlab} ASC LIMIT 10",
                "chain_filter_top", *tables,
            )  # fmt: skip
            for ce, cv in [(e, v) for e in child_enums[:2] for v in e.enum_values]:
                add(
                    P([f"How many {sw}{sn} have {ctx.words(ce.name)} {cv} and sit under "
                       f"{_a(singular(tn))} with {tw} {tv}?"]),
                    f"SELECT COUNT(*) AS <n> {frm}"
                    + _where(base_where + [f"<c>.{ce.name} = '{cv}'", clause]),
                    "chain_two_filters", *tables,
                )  # fmt: skip
        k = P([2, 3, 5])
        add(
            P([f"Which {tn} have at most {k} {sw}{sn}? Show {tlab} and <n>, fewest first, "
               f"ties by {tlab}, top 20."]),
            f"SELECT {last}.{tlab}, COUNT(*) AS <n> {frm}{_where(base_where)} "
            f"GROUP BY {last}.{tlab}, {last}.{tkey} HAVING COUNT(*) <= {k} "
            f"ORDER BY <n> ASC, {last}.{tlab} ASC LIMIT 20",
            "chain_having", *tables,
        )  # fmt: skip
        for m in ms[:1]:
            _, unit = _value_expr(m)
            expr = f"<c>.{m.name} / 100.0" if unit else f"<c>.{m.name}"
            mw, sfx = ctx.words(m.name), (f" in {unit}" if unit else "")
            add(
                P([f"Top 5 {tn} by total {mw}{sfx} of {sw}{sn}; NULL values are ignored, "
                   f"ties by {tlab}."]),
                f"SELECT {last}.{tlab}, ROUND(SUM({expr}), 2) AS <v> {frm}"
                f"{_where(base_where)} GROUP BY {last}.{tlab}, {last}.{tkey} "
                f"ORDER BY <v> DESC NULLS LAST, {last}.{tlab} ASC LIMIT 5",
                "chain_sum", *tables,
            )  # fmt: skip
        for ce in child_enums[:1]:
            cv = ctx.rng.choice(ce.enum_values)
            add(
                P([f"For each {singular(tn)}, what percent of {sw}{sn} have "
                   f"{ctx.words(ce.name)} {cv}? "
                   f"Show {tlab} and pct, rounded to 2 decimals, ties by {tlab}, top 10."]),
                f"SELECT {last}.{tlab}, ROUND(100.0 * SUM(CASE WHEN <c>.{ce.name} = '{cv}' "
                f"THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 2) AS pct {frm}"
                f"{_where(base_where)} GROUP BY {last}.{tlab}, {last}.{tkey} "
                f"ORDER BY {last}.{tlab} ASC LIMIT 10",
                "chain_ratio", *tables,
            )  # fmt: skip
        for te in term_enums[:2]:
            add(
                P([f"Count {sw}{sn} for each {ctx.words(te.name)} of the {tn}; any row order is "
                   "fine."]),
                f"SELECT {last}.{te.name}, COUNT(*) AS <n> {frm}{_where(base_where)} "
                f"GROUP BY {last}.{te.name}",
                "chain_by_enum", *tables,
            )  # fmt: skip
        add(
            P([f"Which {tn} have at least {k} {sw}{sn}? Show the first 20 by {tlab}, with the "
               "count as <n>."]),
            f"SELECT {last}.{tlab}, COUNT(*) AS <n> {frm}{_where(base_where)} "
            f"GROUP BY {last}.{tlab}, {last}.{tkey} HAVING COUNT(*) >= {k} "
            f"ORDER BY {last}.{tlab} ASC LIMIT 20",
            "chain_having_asc", *tables,
        )  # fmt: skip
        for ce in child_enums[:2]:
            for te in term_enums[:2]:
                add(
                    P([f"For each {tn}, count {sw}{sn} by {ctx.words(ce.name)} and by "
                       f"{ctx.words(te.name)}; list every pair, any row order."]),
                    f"SELECT {last}.{te.name}, <c>.{ce.name}, COUNT(*) AS <n> {frm}"
                    f"{_where(base_where)} GROUP BY {last}.{te.name}, <c>.{ce.name}",
                    "chain_crosstab", *tables,
                )  # fmt: skip
        add(
            P([f"For each {tn}, the number of {sw}{sn}, listed as {tlab} and <n>; the order of "
               "rows does not matter."]),
            f"SELECT {last}.{tlab}, COUNT(*) AS <n> {frm}{_where(base_where)} "
            f"GROUP BY {last}.{tlab}, {last}.{tkey}",
            "chain_group_noorder", *tables,
        )  # fmt: skip
        for m in ms[:1]:
            _, unit = _value_expr(m)
            expr = f"<c>.{m.name} / 100.0" if unit else f"<c>.{m.name}"
            mw, sfx = ctx.words(m.name), (f" in {unit}" if unit else "")
            add(
                P([f"Bottom 5 {tn} by total {mw}{sfx} of {sw}{sn}, lowest first; NULL totals "
                   f"sort last, ties by {tlab}."]),
                f"SELECT {last}.{tlab}, ROUND(SUM({expr}), 2) AS <v> {frm}"
                f"{_where(base_where)} GROUP BY {last}.{tlab}, {last}.{tkey} "
                f"ORDER BY <v> ASC, {last}.{tlab} ASC LIMIT 5",
                "chain_sum_bottom", *tables,
            )  # fmt: skip
        if pk:
            for te in term_enums[:1]:
                tv = ctx.rng.choice(te.enum_values)
                add(
                    P([f"How many different {sn} reach {_a(singular(tn))} whose "
                       f"{ctx.words(te.name)} is "
                       f"{tv}? Count each {sn} once."]),
                    f"SELECT COUNT(DISTINCT <c>.{pk}) AS <n> {frm}"
                    + _where(base_where + [f"{last}.{te.name} = '{tv}'"]),
                    "chain_distinct", *tables,
                )  # fmt: skip


def _business_joins(ctx: _Ctx) -> None:
    """Joins whose question names a defined term (CLAUDE.md): MRR, revenue, active customer,
    open tickets. Only added when the tables exist in the schema."""
    names = ctx.schema.table_names
    for question, sql, tables in _BUSINESS_JOINS:
        if all(t in names for t in tables):
            ctx.add(question, sql, "business_join", *tables)


def _structure_kinds(ctx: _Ctx, t: TableInfo) -> None:
    """Join shapes with other clause mixes (EXISTS on a third table, anti-join with a filter,
    COUNT DISTINCT + HAVING, MIN/MAX date per group, AVG threshold, CASE counts, scalar joins).
    Each adds skeletons the chain kinds do not reach."""
    P, add = ctx.phrase, ctx.add
    priority = t.name in _PRIORITY_CHILDREN
    pk = _pk(ctx, t)
    scope = _SCOPE.get(t.name)
    scope_clause, sw = "", ""
    if scope and any(c.name == scope[0] for c in t.columns):
        scope_clause = f"<c>.{scope[0]} = '{scope[1]}'"
        sw = scope[2] + " "
    base_where = [scope_clause] if scope_clause else []
    sn = ctx.noun(t.name)
    child_enums = _enums(ctx, t)
    times = _times(ctx, t)
    ms = [m for m in _measures(ctx, t) if "mrr" not in m.name]
    for path in _fk_paths(ctx, t, 2 if priority else 1):
        aliases = _CHAIN_ALIASES[: len(path) + 1]
        frm = f"FROM {path[0][0]} <c>"
        for i, (_ft, fc, tt, rc) in enumerate(path):
            frm += f" JOIN {tt} {aliases[i + 1]} ON {aliases[i]}.{fc} = {aliases[i + 1]}.{rc}"
        term = ctx.schema.table(path[-1][2])
        last = aliases[-1]
        tlab = _label(ctx, term) or _pk(ctx, term) or path[-1][3]
        tkey = path[-1][3]
        tn = ctx.noun(term.name)
        tables = tuple([t.name] + [p[2] for p in path])
        visited = set(tables)
        # 1. correlated EXISTS on a third table reached from the terminal table
        if len(path) == 1:
            for fk3 in _single_fks(term):
                if fk3.ref_table in visited or fk3.ref_table not in ctx.schema.table_names:
                    continue
                x = ctx.schema.table(fk3.ref_table)
                add(
                    P([f"How many {sw}{sn} sit under {_a(singular(tn))} that also has "
                       f"{_a(singular(ctx.noun(x.name)))} record?"]),
                    f"SELECT COUNT(*) AS <n> {frm} WHERE EXISTS (SELECT 1 FROM {x.name} <h> "
                    f"WHERE <h>.{fk3.ref_columns[0]} = {last}.{fk3.columns[0]})"
                    + "".join(f" AND {w}" for w in base_where),
                    "join_exists_third", *tables, x.name,
                )  # fmt: skip
                break
        # 2. anti-join: parents with no child row matching a child filter
        if len(path) == 1 and child_enums:
            ce = child_enums[0]
            cv = ctx.rng.choice(ce.enum_values)
            add(
                P([f"List {tn} with no {sw}{sn} where {ctx.words(ce.name)} is {cv}; show "
                   f"{tlab} and ties by {tlab}, first 10."]),
                f"SELECT <c>.{tlab} FROM {path[0][2]} <c> WHERE NOT EXISTS (SELECT 1 FROM "
                f"{t.name} <h> WHERE <h>.{path[0][1]} = <c>.{path[0][3]} "
                f"AND <h>.{ce.name} = '{cv}') ORDER BY <c>.{tlab} ASC LIMIT 10",
                "join_anti_filtered", t.name, path[0][2],
            )  # fmt: skip
        # 3. COUNT DISTINCT per group with HAVING
        if pk:
            k = P([2, 3])
            add(
                P([f"For each {singular(tn)}, how many distinct {sn} records does it have? "
                   f"Keep only groups with at least {k}; show {tlab} and <n>, ties by {tlab}."]),
                f"SELECT {last}.{tlab}, COUNT(DISTINCT <c>.{pk}) AS <n> {frm}"
                f"{_where(base_where)} GROUP BY {last}.{tlab}, {last}.{tkey} "
                f"HAVING COUNT(DISTINCT <c>.{pk}) >= {k}",
                "join_distinct_having", *tables,
            )  # fmt: skip
        # 4. MIN / MAX date per group, ordered by the group label
        for ts in times[:1]:
            tw = ctx.words(ts.name)
            add(
                P([f"For each {singular(tn)}, the earliest and latest {tw} among its {sn}: "
                   f"columns {tlab}, first_at, last_at; ties by {tlab}, first 10."]),
                f"SELECT {last}.{tlab}, MIN(<c>.{ts.name}) AS first_at, "
                f"MAX(<c>.{ts.name}) AS last_at {frm}"
                f"{_where(base_where + [f'<c>.{ts.name} IS NOT NULL'])} "
                f"GROUP BY {last}.{tlab}, {last}.{tkey} ORDER BY {last}.{tlab} ASC LIMIT 10",
                "join_minmax_date", *tables,
            )  # fmt: skip
        # 5. AVG per group with a threshold (non-negative measures only)
        for m in ms[:1]:
            _, unit = _value_expr(m)
            expr = f"<c>.{m.name} / 100.0" if unit else f"<c>.{m.name}"
            mw = ctx.words(m.name) + (f" in {unit}" if unit else "")
            add(
                P([f"For each {singular(tn)}, the average {mw} of its {sn}, keeping only groups "
                   f"whose average is above zero; show {tlab} and <a>, ties by {tlab}."]),
                f"SELECT {last}.{tlab}, ROUND(AVG({expr}), 2) AS <a> {frm}"
                f"{_where(base_where)} GROUP BY {last}.{tlab}, {last}.{tkey} "
                f"HAVING AVG({expr}) > 0",
                "join_avg_threshold", *tables,
            )  # fmt: skip
        # 6. CASE buckets per group (no ORDER BY)
        for ce in child_enums[:1]:
            cv = ctx.rng.choice(ce.enum_values)
            add(
                P([f"For each {singular(tn)}, count {sw}{sn} with {ctx.words(ce.name)} {cv} as "
                   f"<n> and the rest as other_n; columns {tlab}, <n>, other_n."]),
                f"SELECT {last}.{tlab}, SUM(CASE WHEN <c>.{ce.name} = '{cv}' THEN 1 ELSE 0 END) "
                f"AS <n>, SUM(CASE WHEN <c>.{ce.name} = '{cv}' THEN 0 ELSE 1 END) AS other_n "
                f"{frm}{_where(base_where)} GROUP BY {last}.{tlab}, {last}.{tkey}",
                "join_case_bucket", *tables,
            )  # fmt: skip
        # 7. scalar aggregate over the join (no GROUP BY)
        for m in ms[:1]:
            _, unit = _value_expr(m)
            expr = f"<c>.{m.name} / 100.0" if unit else f"<c>.{m.name}"
            unit_sfx = f" in {unit}" if unit else ""
            add(
                P([f"What is the overall average {ctx.words(m.name)}{unit_sfx} of {sw}{sn} "
                   "that belong to "
                   f"{_a(singular(tn))}? NULL values are skipped."]),
                f"SELECT ROUND(AVG({expr}), 2) AS <a> {frm}{_where(base_where)}",
                "join_scalar_avg", *tables,
            )  # fmt: skip


def _window_patterns(ctx: _Ctx, t: TableInfo) -> None:
    """Window functions, CASE expressions, LEFT JOIN + COALESCE, NOT EXISTS with filter,
    COUNT(DISTINCT) per group, percent-of-total, top-1 per group, quarter buckets.
    Questions name the output columns whenever the SQL aliases them."""
    n = ctx.noun(t.name)
    P, add = ctx.phrase, ctx.add
    pk = _pk(ctx, t)
    enums = _enums(ctx, t)
    times = _times(ctx, t)
    fkcols = [c for c in sorted(_fk_cols(t)) if not ctx.pii(t.name, c)]
    for m in _measures(ctx, t):
        expr, unit = _value_expr(m)
        mw, sfx = ctx.words(m.name), (f" in {unit}" if unit else "")
        add(
            P(
                [
                    f"Split {n} with a non-NULL {mw}{sfx} into above_average (strictly greater "
                    f"than the average {mw}{sfx}) and at_or_below_average (all others): columns "
                    "bucket, <n>.",
                    f"Count {n} with a non-NULL {mw}{sfx} by whether it is strictly greater "
                    "than the average, as bucket (above_average or at_or_below_average) and <n>.",
                ]
            ),
            f"SELECT CASE WHEN {expr_of(m)} > (SELECT AVG({expr_of(m)}) FROM {t.name}) "
            f"THEN 'above_average' ELSE 'at_or_below_average' END AS bucket, COUNT(*) AS <n> "
            f"FROM {t.name} WHERE {m.name} IS NOT NULL GROUP BY 1 ORDER BY 1",
            "case_bucket",
            t.name,
        )
        if pk:
            add(
                P(
                    [
                        f"Rank {n} by {mw}{sfx}: columns id, rnk, top 10 only.",
                        f"Give the top 10 {n} a rank by {mw}, showing id and rnk.",
                    ]
                ),
                f"SELECT * FROM (SELECT {pk} AS id, RANK() OVER (ORDER BY {m.name} DESC) AS rnk "
                f"FROM {t.name} WHERE {m.name} IS NOT NULL) r ORDER BY rnk, id LIMIT 10",
                "rank_window",
                t.name,
            )
        for c in enums:
            w, nsing = ctx.words(c.name), singular(n)
            if pk:
                add(
                    P(
                        [
                            f"For each {w}, the one {nsing} with the highest {mw}: columns "
                            f"{c.name}, top_id and top_value.",
                            f"Per {w}, show the single {nsing} with the top {mw}, as "
                            f"{c.name}, top_id, top_value.",
                        ]
                    ),
                    f"SELECT {c.name}, top_id, top_value FROM (SELECT {c.name}, {pk} AS top_id, "
                    f"{expr} AS top_value, ROW_NUMBER() OVER (PARTITION BY {c.name} "
                    f"ORDER BY {m.name} DESC, {pk} ASC) AS rn FROM {t.name} "
                    f"WHERE {m.name} IS NOT NULL AND {c.name} IS NOT NULL) ranked "
                    f"WHERE rn = 1 ORDER BY {c.name} ASC",
                    "top1_per_group",
                    t.name,
                )
    for ts in times:
        tw = ctx.words(ts.name)
        for m in _measures(ctx, t)[:2]:
            expr, unit = _value_expr(m)
            mw, sfx = ctx.words(m.name), (f" in {unit}" if unit else "")
            monthly = (
                f"SELECT date_trunc('month', {ts.name}) AS month, SUM({expr}) AS total "
                f"FROM {t.name} WHERE {ts.name} IS NOT NULL "
                f"AND {ts.name} <= {ctx.pin} GROUP BY 1"
            )
            add(
                P(
                    [
                        f"Show the running total of {mw}{sfx} by month of {tw}: columns month "
                        "and running_total.",
                        f"Cumulative {mw}{sfx} per month of {tw}, as month and running_total.",
                    ]
                ),
                f"SELECT month, ROUND(SUM(total) OVER (ORDER BY month), 2) AS running_total "
                f"FROM ({monthly}) m ORDER BY month",
                "running_sum",
                t.name,
            )
            add(
                P(
                    [
                        f"For the latest 12 months of {tw}, show total {mw}{sfx} and the previous "
                        "month's total: columns month, total, prev_total.",
                        f"Month by month {mw}{sfx} by {tw}, with the prior month as prev_total, "
                        "latest 12 only.",
                    ]
                ),
                f"SELECT month, total, prev_total FROM (SELECT date_trunc('month', {ts.name}) "
                f"AS month, ROUND(SUM({expr}), 2) AS total, LAG(ROUND(SUM({expr}), 2)) OVER "
                f"(ORDER BY date_trunc('month', {ts.name})) AS prev_total FROM {t.name} "
                f"WHERE {ts.name} IS NOT NULL AND {ts.name} <= {ctx.pin} GROUP BY 1) s "
                "ORDER BY month DESC LIMIT 12",
                "lag_change",
                t.name,
            )
        add(
            P(
                [
                    f"How many {n} per calendar quarter by {tw}, latest 8 quarters: columns "
                    "quarter and <n>.",
                    f"Quarterly count of {n} based on {tw}, as quarter and <n>, newest first.",
                ]
            ),
            "SELECT to_char(date_trunc('quarter', " + ts.name + "), 'YYYY\"Q\"Q') AS quarter, "
            f"COUNT(*) AS <n> FROM {t.name} WHERE {ts.name} IS NOT NULL "
            "GROUP BY 1 ORDER BY 1 DESC LIMIT 8",
            "quarter_bucket",
            t.name,
        )
    for c in enums:
        w = ctx.words(c.name)
        v = ctx.rng.choice(c.enum_values)
        add(
            P(
                [
                    f"What percent of {n} with a non-NULL {w} falls into each {w} value? "
                    f"Columns {c.name} and pct, largest first.",
                    f"Share of {n} (NULL {w} excluded) per {w} as pct of that total, columns "
                    f"{c.name} and pct.",
                ]
            ),
            f"SELECT {c.name}, ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct "
            f"FROM {t.name} WHERE {c.name} IS NOT NULL GROUP BY {c.name} "
            "ORDER BY pct DESC, " + c.name + " ASC",
            "pct_of_total",
            t.name,
        )
        add(
            P(
                [
                    f"What share of ALL {n} (rows where {w} is NULL stay in the denominator) "
                    f"have {w} {v}? Return it as pct, rounded to 2 decimals.",
                    f"Percent of all {n}, NULL {w} counted as not {v}, with {w} {v}, as pct.",
                ]
            ),
            f"SELECT ROUND(100.0 * SUM(CASE WHEN {c.name} = '{v}' THEN 1 ELSE 0 END) "
            f"/ NULLIF(COUNT(*), 0), 2) AS pct FROM {t.name}",
            "case_ratio",
            t.name,
        )
        for fkc in fkcols:
            fw = ctx.words(fkc)
            add(
                P(
                    [
                        f"For each {w}, how many distinct {fw} appear in {n}: columns {c.name} "
                        "and <n>.",
                        f"Count of different {fw} per {w} among {n}, as <n>.",
                    ]
                ),
                f"SELECT {c.name}, COUNT(DISTINCT {fkc}) AS <n> FROM {t.name} "
                f"WHERE {c.name} IS NOT NULL GROUP BY {c.name} ORDER BY <n> DESC, {c.name} ASC",
                "distinct_per_group",
                t.name,
            )
    for fk in _single_fks(t):
        if fk.ref_table == t.name or fk.ref_table not in ctx.schema.table_names:
            continue
        if ctx.pii(t.name, fk.columns[0]):
            continue
        parent = ctx.schema.table(fk.ref_table)
        pn, fkc, rc = ctx.noun(parent.name), fk.columns[0], fk.ref_columns[0]
        lab = _label(ctx, parent) or _pk(ctx, parent) or rc
        add(
            P(
                [
                    f"List the 10 {pn} with the fewest {n}, including zero: columns {lab} and n.",
                    f"Count {n} for every {singular(pn)}, zero if none: {lab} and n.",
                ]
            ),
            f"SELECT <p>.{lab}, COALESCE(x.<n>, 0) AS <n> FROM {parent.name} <p> LEFT JOIN "
            f"(SELECT {fkc} AS pid, COUNT(*) AS <n> FROM {t.name} WHERE {fkc} IS NOT NULL "
            f"GROUP BY {fkc}) x ON x.pid = <p>.{rc} ORDER BY <n> ASC, <p>.{rc} ASC LIMIT 10",
            "left_join_zero",
            parent.name,
            t.name,
        )
        for c in enums:
            w = ctx.words(c.name)
            for v in c.enum_values[:2]:
                add(
                    P(
                        [
                            f"How many {pn} have no {n} with {w} {v}?",
                            f"Count {pn} with no {n} where {w} is {v}.",
                        ]
                    ),
                    f"SELECT COUNT(*) AS <n> FROM {parent.name} <p> WHERE NOT EXISTS (SELECT 1 "
                    f"FROM {t.name} <c> WHERE <c>.{fkc} = <p>.{rc} AND <c>.{c.name} = '{v}')",
                    "anti_join_filter",
                    parent.name,
                    t.name,
                )


def _norm_sql(sql: str) -> str:
    return " ".join(sql.lower().split())


@functools.lru_cache(maxsize=1)
def _golden_sqls() -> tuple[str, ...]:
    """Normalised SQL of every golden item. Training must never contain their twins."""
    from t2sql.core.config import REPO_ROOT
    from t2sql.validation.golden import load_all_golden

    return tuple(_norm_sql(g.sql) for g in load_all_golden(REPO_ROOT / "data" / "eval" / "golden"))


def is_golden_twin(sql: str) -> bool:
    """True when `sql` is a near-copy (difflib ratio > 0.9) of any golden SQL."""
    return _twin_of_golden(_norm_sql(sql))


@functools.cache
def _twin_of_golden(q: str) -> bool:
    for g in _golden_sqls():
        # ratio <= 2*min(len)/(len sum): skip most pairs before the expensive matcher
        if 2 * min(len(q), len(g)) <= 0.9 * (len(q) + len(g)):
            continue
        m = difflib.SequenceMatcher(None, q, g, autojunk=False)
        if m.real_quick_ratio() > 0.9 and m.quick_ratio() > 0.9 and m.ratio() > 0.9:
            return True
    return False


_CLAUSE_FLAGS = ("GROUP BY", "HAVING", "ORDER BY")


def skeleton(sql: str) -> tuple:
    """Structure with literals removed: sorted tables, JOIN count, GROUP BY, HAVING, ORDER BY."""
    s = re.sub(r"'[^']*'", "?", sql)
    s = re.sub(r"(?<![\w.])\d+(\.\d+)?", "?", s)
    tables = tuple(sorted(set(re.findall(r"\b(?:FROM|JOIN)\s+(\w+)", s))))
    joins = len(re.findall(r"\bJOIN\b", s))
    flags = tuple(bool(re.search(rf"\b{c}\b", s)) for c in _CLAUSE_FLAGS)
    return (tables, joins, flags)


def _rank(c: Candidate) -> int:
    return zlib.crc32(c.sql.encode())


def _cap_skeletons(cands: list[Candidate], cap: int = 25) -> list[Candidate]:
    """At most `cap` candidates per skeleton; the kept ones are chosen by a stable hash."""
    groups: dict[tuple, list[Candidate]] = {}
    for c in cands:
        groups.setdefault(skeleton(c.sql), []).append(c)
    keep: set[int] = set()
    for members in groups.values():
        for c in sorted(members, key=_rank)[:cap]:
            keep.add(id(c))
    return [c for c in cands if id(c) in keep]


def _cap_two_filters(cands: list[Candidate], share: float = 0.15) -> list[Candidate]:
    """chain_two_filters at most `share` of join candidates, round-robin over table sets."""
    tf = [c for c in cands if c.pattern == "chain_two_filters"]
    others = sum(1 for c in cands if len(set(c.tables)) > 1 and c.pattern != "chain_two_filters")
    limit = int(share * others / (1 - share))
    if len(tf) <= limit:
        return cands
    by_set: dict[tuple, list[Candidate]] = {}
    for c in sorted(tf, key=_rank):
        by_set.setdefault(tuple(sorted(set(c.tables))), []).append(c)
    chosen: set[int] = set()
    keys = sorted(by_set)
    while len(chosen) < limit and any(by_set.values()):
        for key in keys:
            if by_set[key] and len(chosen) < limit:
                chosen.add(id(by_set[key].pop(0)))
    return [c for c in cands if c.pattern != "chain_two_filters" or id(c) in chosen]


def generate_all(
    schema: SchemaInfo,
    dictionary: Dictionary | None,
    seed: int = 0,
    *,
    ref_now: datetime = SAAS_REF_NOW,
) -> list[Candidate]:
    """Every pattern applied to every fitting table/column. Deterministic for a given seed.

    `ref_now` is the database's reference "today" (the profile's ref_now). Callers building a
    non-saas store must pass it; the default is the saas pin.
    """
    ctx = _Ctx(schema, dictionary, seed, ref_now)
    for t in sorted(schema.tables, key=lambda x: x.name):
        _simple(ctx, t)
        _measure_patterns(ctx, t)
        _join_patterns(ctx, t)
        _extra_table(ctx, t)
        _extra_joins(ctx, t)
        _join_mix(ctx, t)
        _chain_block(ctx, t)
        _structure_kinds(ctx, t)
        _window_patterns(ctx, t)
    _metric_patterns(ctx)
    _business_joins(ctx)
    kept = [c for c in ctx.out if not is_golden_twin(c.sql)]
    return _cap_two_filters(_cap_skeletons(kept))
