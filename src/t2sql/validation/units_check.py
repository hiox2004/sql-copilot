"""Units and metric-source checks: FLAG generated SQL whose units or sources look wrong.

Three deterministic rules. Each returns Flag objects (same shape as validation.sanity.Flag) and
never changes the SQL or blocks it:

  money_in_cents          An outer output column whose name says money (dollar, usd, revenue,
                          amount, mrr) sums a *_cents column, and nothing in that projection
                          divides by 100 (or multiplies by 0.01). Silent when the question
                          itself asks for cents.
  single_revenue_source   The question asks about revenue, and the SQL reads payments but
                          references only one of payments.order_id / payments.invoice_id. The
                          agreed revenue definition covers orders AND invoices. Silent when the
                          question names only one of orders / invoices (that is a scoped
                          question), and silent when the SQL references neither key.
  mrr_active_only         The question asks about MRR, and every status filter on subscriptions
                          allows only 'active' (past_due is missing from MRR).

Known limits (on purpose, to keep false alarms low):
  - Only the outer SELECTs are checked for money_in_cents (CTE and subquery names are not
    user-facing output). Output names must match `columns` when columns is given.
  - Scaling is recognised only as a literal divide by 100 or multiply by 0.01 inside the same
    projection. A scale applied in a CTE, a view or a separate column is not seen.
  - Column owners come from table qualifiers. An unqualified status column counts as
    subscriptions only when subscriptions is the only base table in the query.
  - `rows` is accepted for the shared check signature. These rules read only the SQL text;
    value-based checks live in validation.sanity.
  - Overlap: mrr_active_only is a narrower cousin of definition_check's mrr_status_incomplete.
    Both are kept so each can be measured on its own.

Pure Python, no database access. The dialect is passed as a sqlglot dialect name, as in
definition_check.py. None uses sqlglot's generic dialect.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

import sqlglot
from sqlglot import exp

from t2sql.validation.sanity import Flag

MONEY_WORDS = ("dollar", "usd", "revenue", "amount", "mrr")
CENTS_Q = re.compile(r"(?<!\w)cents?(?!\w)", re.I)
REVENUE_Q = re.compile(r"(?<!\w)revenue(?!\w)", re.I)
MRR_Q = re.compile(r"(?<!\w)mrr(?!\w)|monthly recurring revenue", re.I)
ORDER_Q = re.compile(r"(?<!\w)orders?(?!\w)", re.I)
INVOICE_Q = re.compile(r"(?<!\w)invoices?(?!\w)", re.I)
PERCENT_Q = re.compile(r"(?<!\w)(percent\w*|share|shares|proportion|ratio)(?!\w)|%", re.I)
POPULATION_Q = re.compile(r"(?<!\w)active (?:subscriptions?|customers?|accounts?)(?!\w)", re.I)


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


def _is_ratio(node: exp.Expression) -> bool:
    """True when a division has cents on both sides: a unitless share, not a money amount."""
    for div in node.find_all(exp.Div):
        left = any(c.name.lower().endswith("_cents") for c in div.this.find_all(exp.Column))
        right = any(c.name.lower().endswith("_cents") for c in div.expression.find_all(exp.Column))
        if left and right:
            return True
    return False


def _outer_selects(tree: exp.Expression) -> list[exp.Select]:
    return [s for s in tree.find_all(exp.Select) if s.find_ancestor(exp.Select) is None]


def _check_money_in_cents(
    tree: exp.Expression, columns: Sequence[str], question: str
) -> list[Flag]:
    if CENTS_Q.search(question) or PERCENT_Q.search(question):
        return []
    wanted = {c.lower() for c in columns}
    out: list[Flag] = []
    for sel in _outer_selects(tree):
        for proj in sel.expressions:
            name = proj.alias_or_name
            lowered = name.lower()
            if not lowered or lowered.endswith("_cents"):
                continue
            if wanted and lowered not in wanted:
                continue
            if not any(word in lowered for word in MONEY_WORDS):
                continue
            cents = [c.name for c in proj.find_all(exp.Column) if c.name.lower().endswith("_cents")]
            if cents and not _is_scaled(proj) and not _is_ratio(proj):
                out.append(
                    Flag(
                        "money_in_cents",
                        f"column '{name}' is built from {cents[0]} (cents) with no division "
                        "by 100; the definition is dollars",
                    )
                )
    return out


def _check_single_revenue_source(
    tree: exp.Expression, question: str, tmap: dict[str, str]
) -> list[Flag]:
    if not REVENUE_Q.search(question) or MRR_Q.search(question):
        return []
    if "payments" not in tmap.values():
        return []
    # The question names exactly one of orders / invoices: that is a scoped question, not a gap.
    if (ORDER_Q.search(question) is not None) != (INVOICE_Q.search(question) is not None):
        return []
    # Only filters and join keys count. A key used inside a SELECT CASE is a split of the total.
    used: set[str] = set()
    for col in tree.find_all(exp.Column):
        if col.name.lower() not in {"order_id", "invoice_id"} or _owner(col, tmap) != "payments":
            continue
        if col.find_ancestor(exp.Where, exp.Join) is not None:
            used.add(col.name.lower())
    if len(used) != 1:
        return []
    only = next(iter(used))
    missing = "invoices" if only == "order_id" else "orders"
    return [
        Flag(
            "single_revenue_source",
            f"revenue is read from payments via {only} only; the definition covers orders "
            f"and invoices, so {missing} payments are missing",
        )
    ]


def _status_literals(tree: exp.Expression, tmap: dict[str, str]) -> set[str] | None:
    """Every status value the query allows for subscriptions, or None if any filter is unclear."""
    base_tables = set(tmap.values())
    values: set[str] = set()

    def is_subscription_status(col: exp.Column) -> bool:
        if col.name.lower() != "status":
            return False
        if col.table:
            return _owner(col, tmap) == "subscriptions"
        return base_tables == {"subscriptions"}

    for node in tree.find_all(exp.EQ, exp.In):
        if isinstance(node, exp.EQ):
            pairs = ((node.this, node.expression), (node.expression, node.this))
            for col, lit in pairs:
                col, lit = _unwrap(col), _unwrap(lit)
                if isinstance(col, exp.Column) and is_subscription_status(col):
                    if isinstance(lit, exp.Literal) and lit.is_string:
                        values.add(lit.this.lower())
                    else:
                        return None
        else:
            col = _unwrap(node.this)
            if isinstance(col, exp.Column) and is_subscription_status(col):
                literals = node.expressions
                if node.args.get("query") is not None or not all(
                    isinstance(e, exp.Literal) and e.is_string for e in literals
                ):
                    return None
                values |= {e.this.lower() for e in literals}
    return values


def _check_mrr_active_only(tree: exp.Expression, question: str, tmap: dict[str, str]) -> list[Flag]:
    if not MRR_Q.search(question) or "subscriptions" not in tmap.values():
        return []
    # The question restricts the population itself ("per active subscription"): not a gap.
    if POPULATION_Q.search(question):
        return []
    values = _status_literals(tree, tmap)
    if values and values == {"active"}:
        return [
            Flag(
                "mrr_active_only",
                "MRR filters subscriptions.status to 'active' only; the definition also "
                "includes 'past_due'",
            )
        ]
    return []


def check_units(
    sql: str,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
    question: str = "",
    *,
    sqlglot_dialect: str | None = None,
) -> list[Flag]:
    """Unit and metric-source flags for one (question, SQL) pair. Empty list = nothing flagged.

    `columns` are the output column names of the result. `rows` is unused by these rules (see
    the module docstring). Unparseable SQL returns no flags; the Guard reports parse errors.
    """
    del rows  # shared signature only; these rules read the SQL text
    if not sql:
        return []
    tree = _parse(sql, sqlglot_dialect)
    if tree is None:
        return []
    tmap = _table_map(tree)
    flags: list[Flag] = []
    flags += _check_money_in_cents(tree, columns, question)
    flags += _check_single_revenue_source(tree, question, tmap)
    flags += _check_mrr_active_only(tree, question, tmap)
    return flags
