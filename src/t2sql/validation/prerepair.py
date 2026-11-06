"""Deterministic pre-repair: fix a mistyped column name without asking the model again.

Why: a model retry costs about 7 s on the laptop. When the database says a column does not exist
and exactly one real, non-personal column of the tables the query uses is a clear match, we can
rename it ourselves and let the Guard and EXPLAIN check the result again, skipping the model.

Rules (see docs/results/008-prerepair-design.md):
- Only the bad column identifier changes. The result must equal the input with that one column
  renamed, checked on the syntax tree; otherwise we return None.
- Personal (pii) columns are never candidates.
- Exactly one distinct candidate name must clear the threshold, else None (ambiguous).
- Database-specific error wording is passed in as `error_patterns`; no default, so no dialect
  names live here.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Protocol

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from t2sql.core.schema_models import SchemaInfo

THRESHOLD = 0.8
# Suffix swaps that often separate a model's guess from the real column name.
SUFFIX_SWAPS: tuple[tuple[str, str], ...] = (
    ("_at", "_date"),
    ("_date", "_at"),
    ("_name", "_title"),
    ("_title", "_name"),
)
# Unit tokens: a rename must keep them. SUM(total_amount) -> total_cents is 100x wrong, so a
# unit-changing rename is refused. Plural forms are normalised to singular before comparing.
_UNIT_PLURALS: dict[str, str] = {
    "cents": "cent",
    "days": "day",
    "hours": "hour",
    "seconds": "second",
}
_UNIT_WORDS = frozenset(
    {"cent", "amount", "total", "usd", "pct", "percent", "count", "day", "hour", "second", "ms"}
)
# Matches a single-quoted string literal (odd indexes after re.split with one group).
_STRING_LITERAL = re.compile(r"('(?:[^']|'')*')")


class HasBlockedColumns(Protocol):
    """The part of Dictionary that pre-repair needs: the (table, column) pairs flagged pii."""

    @property
    def blocked_columns(self) -> frozenset[tuple[str, str]]: ...


@dataclass(frozen=True)
class PrerepairResult:
    sql: str | None  # the repaired SQL, or None when pre-repair does not apply
    note: str  # one line saying what happened, for logs and the design study


def extract_bad_identifier(error_text: str, patterns: Iterable[str]) -> str | None:
    """First capture group of the first regex in `patterns` that matches the error text."""
    for pattern in patterns:
        match = re.search(pattern, error_text)
        if match and match.group(1):
            return match.group(1)
    return None


def _variants(name: str) -> set[str]:
    """Spellings of the model's guess that we compare against a real column name."""
    out = {name}
    if name.endswith("s"):
        out.add(name[:-1])  # plural -> singular
    else:
        out.add(name + "s")  # singular -> plural
    for old, new in SUFFIX_SWAPS:
        if name.endswith(old):
            out.add(name[: -len(old)] + new)
    return out


def _units(name: str) -> frozenset[str]:
    """Unit tokens of a column name, singular form: 'total_cents' -> {'total', 'cent'}."""
    tokens = name.lower().split("_")
    known = _UNIT_WORDS | _UNIT_PLURALS.keys()
    return frozenset(_UNIT_PLURALS.get(t, t) for t in tokens if t in known)


def _score(bad: str, column: str) -> float:
    return max(difflib.SequenceMatcher(None, v, column).ratio() for v in _variants(bad))


def _alias_map(tree: exp.Expression) -> dict[str, str]:
    """Qualifier (alias or table name) -> real table name."""
    mapping: dict[str, str] = {}
    for table in tree.find_all(exp.Table):
        if table.name:
            mapping[table.alias_or_name.lower()] = table.name.lower()
    return mapping


def prerepair(
    sql: str,
    error_text: str,
    schema: SchemaInfo,
    dictionary: HasBlockedColumns | None,
    dialect_sqlglot_name: str,
    *,
    bad_identifier: str | None = None,
    error_patterns: Collection[str] = (),
) -> PrerepairResult:
    """Rename one mistyped column when exactly one safe candidate matches; otherwise None."""
    bad = bad_identifier or extract_bad_identifier(error_text, error_patterns)
    if not bad:
        return PrerepairResult(None, "no bad column identifier found in the error")
    bad = bad.lower()
    try:
        tree = sqlglot.parse_one(sql, read=dialect_sqlglot_name)
    except SqlglotError:
        return PrerepairResult(None, "SQL does not parse")

    blocked = dictionary.blocked_columns if dictionary is not None else frozenset()
    aliases = _alias_map(tree)
    used_tables = list(dict.fromkeys(aliases.values()))
    occurrences = [c for c in tree.find_all(exp.Column) if c.name.lower() == bad]
    if not occurrences:
        return PrerepairResult(None, f"{bad!r} is not a column reference in the SQL")

    # Candidate tables: the qualifier's table when every occurrence has one, else all used tables.
    if all(c.table for c in occurrences):
        scopes = {aliases.get(c.table.lower(), "") for c in occurrences}
    else:
        scopes = set(used_tables)
    if not scopes or "" in scopes:
        return PrerepairResult(None, "a qualifier does not match a table in the query")

    candidates: set[str] = set()
    for table_name in scopes:
        try:
            table = schema.table(table_name)
        except KeyError:
            return PrerepairResult(None, f"table {table_name!r} is not in the schema")
        for col in table.columns:
            if (table.name, col.name) in blocked or col.name == bad:
                continue  # pii columns are never candidates
            if _units(col.name) != _units(bad):
                continue  # a rename must keep the unit (cents, amount, total, ...)
            if _score(bad, col.name) >= THRESHOLD:
                candidates.add(col.name)

    if len(candidates) != 1:
        return PrerepairResult(None, f"{len(candidates)} candidates for {bad!r} (need exactly 1)")
    new = candidates.pop()
    if _units(new) != _units(bad):  # defence in depth: the candidate filter above already checks
        return PrerepairResult(None, "rename would change the unit")

    # Rewrite a copy of the tree, then check the text we emit matches it exactly.
    rewritten = tree.copy()
    for node in rewritten.find_all(exp.Column):
        if node.name.lower() == bad:
            node.set("this", exp.to_identifier(new, quoted=node.this.quoted))
    expected = rewritten.sql(dialect=dialect_sqlglot_name)

    # Text-level swap of the identifier, skipping string literals.
    pattern = re.compile(rf"(?<!\w){re.escape(bad)}(?!\w)", re.IGNORECASE)
    parts = _STRING_LITERAL.split(sql)  # odd indexes are the string literals
    new_sql = "".join(p if i % 2 else pattern.sub(new, p) for i, p in enumerate(parts))
    try:
        check = sqlglot.parse_one(new_sql, read=dialect_sqlglot_name)
    except SqlglotError:
        return PrerepairResult(None, "rewritten SQL does not parse")
    if check.sql(dialect=dialect_sqlglot_name) != expected:
        return PrerepairResult(None, "rewrite would change more than the column")
    return PrerepairResult(new_sql, f"renamed {bad!r} to {new!r}")
