"""Placeholder detector: is this SQL a stand-in written when the model had nothing to answer with?

When the model cannot answer, small models often emit SQL such as ``SELECT NULL AS password_hash``
or ``SELECT 0 AS visitors``. That is not an answer. This module recognises two shapes, using the
sqlglot syntax tree (never regex):

1. Every projected expression is NULL (anywhere in the query), even when a FROM clause is present.
2. Every output column of the top-level projection is a constant (a literal, NULL, a boolean, a
   cast or arithmetic of constants), even when a FROM clause is present. The FROM does not make
   it an answer: ``SELECT 'unknown' AS customers FROM organizations`` reads a table and still says
   nothing. Aggregates (COUNT(*)) and constants mixed with real columns are not placeholders.

Subqueries and CTE bodies are not "top-level", so a real query inside them does not hide a
constant output, and a constant inside them does not make a real query look like a placeholder.

Pure and deterministic: no database, no model. ``dialect_name`` is the sqlglot dialect name used to
parse the SQL (the same value as ``Dialect.sqlglot_name``).
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError


def is_placeholder(sql: str, dialect_name: str) -> tuple[bool, str]:
    """Return (True, reason) when `sql` is a placeholder, else (False, reason).

    The reason is a short machine-readable phrase for reports. A query that cannot be parsed is
    never called a placeholder here; the Guard decides on those.
    """
    try:
        statements = sqlglot.parse(sql, read=dialect_name)
    except SqlglotError as exc:
        return False, f"unparseable: {type(exc).__name__}"

    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        return False, "not a single statement"
    tree = statements[0]

    selects = list(tree.find_all(exp.Select))
    if not selects:
        return False, "no SELECT"

    projections = [proj for select in selects for proj in select.expressions]
    if not projections:
        return False, "no projections"

    if all(_is_null(proj) for proj in projections):
        return True, "all projections are NULL"

    top = [proj for select in _top_selects(tree) for proj in select.expressions]
    if top and all(_is_constant(proj) for proj in top):
        return True, "every output column is a constant"

    if tree.find(exp.Table) is not None:
        return False, "reads a table"
    return False, "projects a non-constant expression"


def _top_selects(node: exp.Expression) -> list[exp.Select]:
    """The SELECTs whose output is the answer: the query itself, or each side of a set operation.

    CTE bodies, subqueries and derived tables are not returned; they feed the top-level query.
    """
    if isinstance(node, exp.Select):
        return [node]
    if isinstance(node, exp.SetOperation):
        return _top_selects(node.this) + _top_selects(node.expression)
    if isinstance(node, exp.Subquery):
        return _top_selects(node.this)
    return []


def _unwrap(node: exp.Expression) -> exp.Expression:
    """Strip the alias and redundant parentheses around a projected expression."""
    while isinstance(node, exp.Alias | exp.Paren):
        node = node.this
    return node


def _is_null(node: exp.Expression) -> bool:
    node = _unwrap(node)
    if isinstance(node, exp.Null):
        return True
    if isinstance(node, exp.Cast | exp.TryCast):
        return _is_null(node.this)
    return False


def _is_constant(node: exp.Expression) -> bool:
    """True for literals, NULL, booleans, casts and arithmetic/concatenation of constants."""
    node = _unwrap(node)
    if isinstance(node, exp.Literal | exp.Null | exp.Boolean):
        return True
    if isinstance(node, exp.Neg):
        return _is_constant(node.this)
    if isinstance(node, exp.Cast | exp.TryCast):
        return _is_constant(node.this)
    if isinstance(node, exp.Binary):
        return _is_constant(node.left) and _is_constant(node.right)
    return False
