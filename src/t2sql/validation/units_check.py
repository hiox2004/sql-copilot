"""Units and metric-source checks: FLAG generated SQL whose units or sources look wrong.

Three deterministic rules. Each returns Flag objects (same shape as validation.sanity.Flag) and
never changes the SQL or blocks it. The business parts come from the dictionary's `checks.units`
(see core/dictionary_models.py); a dictionary without that section gets only what needs no
configuration, so no business flags are raised for it.

  money_in_cents          An outer output column whose name says money (the dictionary's
                          money_words) sums a cents column (names ending in the dictionary's
                          cents_suffix), and nothing in that projection divides by 100 (or
                          multiplies by 0.01). Silent when the question itself asks for cents.
  single_revenue_source   The question asks about revenue, and the SQL reads the revenue table but
                          references only one of its source keys (e.g. orders and invoices). The
                          definition covers every source. Silent when the question names only one
                          source (a scoped question), and silent when the SQL references neither.
  narrow_status           The question asks about a measure, and every status filter on its table
                          allows only the narrow values the dictionary names.

Known limits (on purpose, to keep false alarms low):
  - Only the outer SELECTs are checked for money_in_cents (CTE and subquery names are not
    user-facing output). Output names must match `columns` when columns is given.
  - Scaling is recognised only as a literal divide by 100 or multiply by 0.01 inside the same
    projection. A scale applied in a CTE, a view or a separate column is not seen.
  - Column owners come from table qualifiers. An unqualified status column counts as the measure's
    table only when that table is the only base table in the query.
  - `rows` is accepted for the shared check signature. These rules read only the SQL text;
    value-based checks live in validation.sanity.
  - Overlap: narrow_status is a narrower cousin of definition_check's status_wrong. Both are kept
    so each can be measured on its own.

Pure Python, no database access. The dialect is passed as a sqlglot dialect name, as in
definition_check.py. None uses sqlglot's generic dialect. When `dictionary` is None, the active
profile's dictionary is used (see retrieval/active_dictionary).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from functools import lru_cache
from typing import Any

import sqlglot
from sqlglot import exp

from t2sql.core.dictionary_models import Dictionary, UnitChecks
from t2sql.retrieval.active_dictionary import resolve_dictionary
from t2sql.validation.sanity import Flag

CENTS_Q = re.compile(r"(?<!\w)cents?(?!\w)", re.I)
PERCENT_Q = re.compile(r"(?<!\w)(percent\w*|share|shares|proportion|ratio)(?!\w)|%", re.I)


@lru_cache(maxsize=256)
def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


def _parse(sql: str, sqlglot_dialect: str | None) -> exp.Expression | None:
    try:
        return sqlglot.parse_one(sql, read=sqlglot_dialect)
    except sqlglot.errors.SqlglotError:
        return None


def _unwrap(node: exp.Expression) -> exp.Expression:
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _table_map(tree: exp.Expression) -> dict[str, str]:
    """alias or table name -> base table name, for every table reference in the query."""
    out: dict[str, str] = {}
    for t in tree.find_all(exp.Table):
        base = t.name.lower()
        if not base:
            continue
        out[base] = base
        out[t.alias_or_name.lower()] = base
    return out


def _owner(col: exp.Column, tmap: dict[str, str]) -> str | None:
    """Base table that owns a column, or None when the qualifier is missing or unknown."""
    if col.table:
        return tmap.get(col.table.lower())
    return None


def _is_cents_name(name: str, suffix: str | None) -> bool:
    return suffix is not None and name.lower().endswith(suffix)


def _is_scaled(node: exp.Expression) -> bool:
    """True when the expression divides by 100 or multiplies by 0.01 (cents to dollars)."""
    for div in node.find_all(exp.Div):
        right = _unwrap(div.expression)
        if isinstance(right, exp.Literal) and not right.is_string and float(right.this) == 100:
            return True
    for mul in node.find_all(exp.Mul):
        for side in (mul.this, mul.expression):
            side = _unwrap(side)
            if isinstance(side, exp.Literal) and not side.is_string and float(side.this) == 0.01:
                return True
    return False


def _is_ratio(node: exp.Expression, suffix: str | None) -> bool:
    """True when a division has cents on both sides: a unitless share, not a money amount."""
    for div in node.find_all(exp.Div):
        left = any(_is_cents_name(c.name, suffix) for c in div.this.find_all(exp.Column))
        right = any(_is_cents_name(c.name, suffix) for c in div.expression.find_all(exp.Column))
        if left and right:
            return True
    return False


def _outer_selects(tree: exp.Expression) -> list[exp.Select]:
    return [s for s in tree.find_all(exp.Select) if s.find_ancestor(exp.Select) is None]


def _check_money_in_cents(
    tree: exp.Expression, columns: Sequence[str], question: str, units: UnitChecks
) -> list[Flag]:
    suffix = units.cents_suffix
    if not units.money_words or suffix is None:
        return []
    if CENTS_Q.search(question) or PERCENT_Q.search(question):
        return []
    wanted = {c.lower() for c in columns}
    out: list[Flag] = []
    for sel in _outer_selects(tree):
        for proj in sel.expressions:
            name = proj.alias_or_name
            lowered = name.lower()
            if not lowered or _is_cents_name(lowered, suffix):
                continue
            if wanted and lowered not in wanted:
                continue
            if not any(word in lowered for word in units.money_words):
                continue
            cents = [c.name for c in proj.find_all(exp.Column) if _is_cents_name(c.name, suffix)]
            if cents and not _is_scaled(proj) and not _is_ratio(proj, suffix):
                out.append(
                    Flag(
                        "money_in_cents",
                        f"column '{name}' is built from {cents[0]} (cents) with no division "
                        "by 100; the definition is dollars",
                    )
                )
    return out


def _check_single_revenue_source(
    tree: exp.Expression, question: str, tmap: dict[str, str], units: UnitChecks
) -> list[Flag]:
    rs = units.revenue_sources
    assert rs is not None
    if not _rx(rs.question).search(question):
        return []
    if rs.exclude_question and _rx(rs.exclude_question).search(question):
        return []
    if rs.table not in tmap.values():
        return []
    # The question names exactly one source: that is a scoped question, not a gap.
    if sum(1 for s in rs.sources if _rx(s.scope).search(question)) == 1:
        return []
    source_cols = {s.column for s in rs.sources}
    # Only filters and join keys count. A key used inside a SELECT CASE is a split of the total.
    used: set[str] = set()
    for col in tree.find_all(exp.Column):
        if col.name.lower() not in source_cols or _owner(col, tmap) != rs.table:
            continue
        if col.find_ancestor(exp.Where, exp.Join) is not None:
            used.add(col.name.lower())
    if len(used) != 1:
        return []
    only = next(iter(used))
    (missing,) = [s for s in rs.sources if s.column != only]
    labels = " and ".join(s.label for s in rs.sources)
    message = rs.message.format(table=rs.table, present=only, missing=missing.label, labels=labels)
    return [Flag(rs.code, message)]


def _status_literals(
    tree: exp.Expression, tmap: dict[str, str], table: str, column: str
) -> set[str] | None:
    """Every value the query allows for the status column, or None if any filter is unclear."""
    base_tables = set(tmap.values())
    values: set[str] = set()

    def is_target(col: exp.Column) -> bool:
        if col.name.lower() != column:
            return False
        if col.table:
            return _owner(col, tmap) == table
        return base_tables == {table}

    for node in tree.find_all(exp.EQ, exp.In):
        if isinstance(node, exp.EQ):
            pairs = ((node.this, node.expression), (node.expression, node.this))
            for col, lit in pairs:
                col, lit = _unwrap(col), _unwrap(lit)
                if isinstance(col, exp.Column) and is_target(col):
                    if isinstance(lit, exp.Literal) and lit.is_string:
                        values.add(lit.this.lower())
                    else:
                        return None
        else:
            col = _unwrap(node.this)
            if isinstance(col, exp.Column) and is_target(col):
                literals = node.expressions
                if node.args.get("query") is not None or not all(
                    isinstance(e, exp.Literal) and e.is_string for e in literals
                ):
                    return None
                values |= {e.this.lower() for e in literals}
    return values


def _check_narrow_status(
    tree: exp.Expression, question: str, tmap: dict[str, str], units: UnitChecks
) -> list[Flag]:
    ns = units.narrow_status
    assert ns is not None
    if not _rx(ns.question).search(question) or ns.table not in tmap.values():
        return []
    # The question restricts the population itself ("per active subscription"): not a gap.
    if _rx(ns.exempt_question).search(question):
        return []
    values = _status_literals(tree, tmap, ns.table, ns.column)
    if values and values == set(ns.values):
        return [Flag(ns.code, ns.message)]
    return []


def check_units(
    sql: str,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
    question: str = "",
    *,
    sqlglot_dialect: str | None = None,
    dictionary: Dictionary | None = None,
) -> list[Flag]:
    """Unit and metric-source flags for one (question, SQL) pair. Empty list = nothing flagged.

    `columns` are the output column names of the result. `rows` is unused by these rules (see
    the module docstring). Unparseable SQL returns no flags; the Guard reports parse errors.
    """
    del rows  # shared signature only; these rules read the SQL text
    if not sql:
        return []
    units = resolve_dictionary(dictionary).checks.units
    tree = _parse(sql, sqlglot_dialect)
    if tree is None:
        return []
    tmap = _table_map(tree)
    flags: list[Flag] = []
    flags += _check_money_in_cents(tree, columns, question, units)
    if units.revenue_sources is not None:
        flags += _check_single_revenue_source(tree, question, tmap, units)
    if units.narrow_status is not None:
        flags += _check_narrow_status(tree, question, tmap, units)
    return flags
