"""Business-definition checker: FLAGS generated SQL that contradicts the agreed definitions.

The definitions are DATA, in the dictionary's `checks.definitions` (see core/dictionary_models.py
for the shape). This module only knows the shapes a rule can take and how to test SQL against
them. It never rewrites SQL and never blocks it. It returns Flag objects so a caller can log,
show a warning, or count them in an eval. The flag codes and messages come from the dictionary.

Per rule, both parts are deterministic:
  1. Question side: the rule's `question` regex decides whether the question is ABOUT the rule.
     If it does not match, the rule is silent.
  2. SQL side: sqlglot AST checks on the SELECTs that read the rule's table. Only a clear
     contradiction is flagged. Anything the checker does not understand (CASE expressions,
     NOT IN, OR chains, filters in other SELECTs) is treated as "unknown" and NOT flagged.

Rule shapes:
  status    the table's text column must be filtered to exactly `required` values; values in
            `excluded` are a separate event. `measure` (optionally inside SUM) must be used.
  success   a boolean column must be filtered to one value.
  window    a timestamp column must be bounded, and the bound must match the window length the
            question names (or the rule's default). Skipped for questions with a named period.
  calendar  "this month" means the calendar month of the pinned date: no NOW(), no day interval,
            a month bound on the pinned month.

Known limits (each one lowers recall, on purpose, to keep false alarms low):
  - Only SELECTs that bind the rule's table are checked.
  - A status filter that exists anywhere else in the query (CTE, subquery, other SELECT) makes a
    "missing" status flag silent.
  - Status breakdowns ("GROUP BY status" with no filter) are not flagged.
  - Window days come only from INTERVAL / make_interval literals; a date literal bound counts as
    "a window is present" with an unknown length.
  - Unparseable SQL returns no flags (the Guard reports parse errors, not this checker).

Dialect: pass the sqlglot dialect name of the database as sqlglot_dialect (the caller gets it
from the dialect adapter). None uses sqlglot's generic dialect, which parses these queries too.
When `dictionary` is None, the active profile's dictionary is used
(see retrieval/active_dictionary).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

import sqlglot
from sqlglot import exp

from t2sql.core.dictionary_models import DefinitionRule, Dictionary
from t2sql.retrieval.active_dictionary import resolve_dictionary


@dataclass(frozen=True)
class Flag:
    code: str
    message: str


# ---- generic English (not business rules) ---------------------------------------------------
CENTS_Q = re.compile(r"(?<!\w)cents?(?!\w)", re.I)
# Named periods that are not "N days": the window checks stay silent for these.
NON_DAY_PERIOD_Q = re.compile(
    r"(?<!\w)(months?|years?|quarters?|weeks?|today|yesterday|since|ever|all[- ]time|overall|"
    r"lifetime|to date|so far|in total|q[1-4]|annual\w*)(?!\w)",
    re.I,
)
NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "fourteen": 14,
    "twenty": 20,
    "thirty": 30,
    "sixty": 60,
    "ninety": 90,
}
DAYS_Q = re.compile(r"(?<!\w)(\d+|" + "|".join(NUMBER_WORDS) + r")\s*(?:-\s*)?days?(?!\w)", re.I)


def _named_period(question: str) -> bool:
    """True when the question names a period that is not a day count (window checks skip it)."""
    return bool(NON_DAY_PERIOD_Q.search(question))


def question_days(question: str) -> set[int]:
    """Day windows the question names: 'over the last 14 days' -> {14}."""
    out: set[int] = set()
    for m in DAYS_Q.finditer(question):
        token = m.group(1).lower()
        out.add(int(token) if token.isdigit() else NUMBER_WORDS[token])
    return out


@lru_cache(maxsize=256)
def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


# ---- AST helpers ---------------------------------------------------------------------------
def _parse(sql: str, sqlglot_dialect: str | None) -> exp.Expression | None:
    try:
        return sqlglot.parse_one(sql, read=sqlglot_dialect)
    except sqlglot.errors.SqlglotError:
        return None


def _selects(tree: exp.Expression) -> list[exp.Select]:
    return list(tree.find_all(exp.Select))


def _bindings(sel: exp.Select) -> dict[str, str]:
    """alias -> base table name for the tables in this SELECT's own FROM and JOINs."""
    sources = []
    from_clause = sel.args.get("from_") or sel.args.get("from")
    if from_clause is not None:
        sources.append(from_clause.this)
    sources += [j.this for j in (sel.args.get("joins") or [])]
    out: dict[str, str] = {}
    for s in sources:
        if isinstance(s, exp.Table):
            out[s.alias_or_name.lower()] = s.name.lower()
            out[s.name.lower()] = s.name.lower()
    return out


def _binds(sel: exp.Select, table: str) -> bool:
    return table in _bindings(sel).values()


def _own(sel: exp.Select, *classes: type) -> list[exp.Expression]:
    """Nodes of these classes that belong to this SELECT, not to a nested one."""
    return [n for n in sel.find_all(*classes) if n.find_ancestor(exp.Select) is sel]


def _is_col(node: exp.Expression, bind: dict[str, str], table: str, name: str) -> bool:
    if not isinstance(node, exp.Column) or node.name.lower() != name:
        return False
    if node.table:
        return bind.get(node.table.lower()) == table
    return table in bind.values()


def _refs(sel: exp.Select, bind: dict[str, str], table: str, name: str) -> list[exp.Column]:
    return [c for c in _own(sel, exp.Column) if _is_col(c, bind, table, name)]


def _conjuncts(node: exp.Expression) -> list[exp.Expression]:
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.And):
        return _conjuncts(node.this) + _conjuncts(node.expression)
    return [node]


def _where_conjuncts(sel: exp.Select) -> list[exp.Expression]:
    where = sel.args.get("where")
    return _conjuncts(where.this) if where is not None else []


def _unwrap(node: exp.Expression) -> exp.Expression:
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _string_values(c: exp.Expression, bind, table: str, name: str) -> set[str] | None:
    """Values a single WHERE conjunct allows for column `name`, or None if not understood."""
    c = _unwrap(c)
    if isinstance(c, exp.EQ):
        for col, lit in ((c.this, c.expression), (c.expression, c.this)):
            if _is_col(_unwrap(col), bind, table, name) and isinstance(lit, exp.Literal):
                return {lit.this.lower()} if lit.is_string else None
        return None
    if isinstance(c, exp.In) and _is_col(_unwrap(c.this), bind, table, name):
        if c.args.get("query") is None and all(
            isinstance(e, exp.Literal) and e.is_string for e in c.expressions
        ):
            return {e.this.lower() for e in c.expressions}
    return None


def _status_state(
    tree: exp.Expression, sel: exp.Select, bind, table: str, name: str
) -> tuple[str, frozenset[str] | None]:
    """How this SELECT filters a text column.

    ('none', None)     column never referenced in this SELECT and never filtered anywhere in tree
    ('exact', values)  WHERE pins the column to exactly these values
    ('grouped', None)  column only used in GROUP BY (a breakdown, not a filter)
    ('unknown', None)  anything else (CASE, NOT IN, OR, filter in another SELECT)
    """
    if not _refs(sel, bind, table, name):
        # A filter on the column anywhere else in the query may be the real one (CTE, subquery).
        if any(_is_col(c, bind, table, name) for c in tree.find_all(exp.Column)):
            return ("unknown", None)
        return ("none", None)
    values: set[str] | None = None
    for c in _where_conjuncts(sel):
        if c.find(exp.Select):
            continue
        if not any(_is_col(n, bind, table, name) for n in c.find_all(exp.Column)):
            continue
        vals = _string_values(c, bind, table, name)
        if vals is None:
            return ("unknown", None)
        values = vals if values is None else values & vals
    if values is not None:
        return ("exact", frozenset(values))
    group = sel.args.get("group")
    if group is not None and any(_is_col(n, bind, table, name) for n in group.find_all(exp.Column)):
        return ("grouped", None)
    return ("unknown", None)


def _has_not_null(sel: exp.Select, bind, table: str, name: str) -> bool:
    return any(
        isinstance(_unwrap(c), exp.Not)
        and isinstance(_unwrap(c).this, exp.Is)
        and _is_col(_unwrap(c).this.this, bind, table, name)
        for c in _where_conjuncts(sel)
    )


def _success_state(sel: exp.Select, bind, table: str, name: str) -> str:
    """'true' | 'false' | 'missing' | 'unknown' for a boolean column in the WHERE."""
    refs = _refs(sel, bind, table, name)
    if not refs:
        return "missing"
    state = None
    for c in _where_conjuncts(sel):
        c = _unwrap(c)
        if _is_col(c, bind, table, name):
            state = "true"
        elif isinstance(c, exp.Not) and _is_col(_unwrap(c.this), bind, table, name):
            state = "false"
        elif isinstance(c, exp.EQ):
            for col, lit in ((c.this, c.expression), (c.expression, c.this)):
                if _is_col(_unwrap(col), bind, table, name) and isinstance(lit, exp.Boolean):
                    state = "true" if lit.this else "false"
    return state or "unknown"


def _interval_days(node: exp.Expression) -> set[int]:
    """Day counts written as INTERVAL 'N days' / INTERVAL 'N' DAY / make_interval(days => N)."""
    out: set[int] = set()
    for iv in node.find_all(exp.Interval):
        value = iv.this
        if not isinstance(value, exp.Literal):
            continue
        m = re.fullmatch(r"\s*(\d+)\s*(days?)?\s*", value.this, re.I)
        unit = iv.args.get("unit")
        unit_name = str(unit.name if unit is not None else "").upper()
        if m and (unit_name.startswith("DAY") or m.group(2)):
            out.add(int(m.group(1)))
    for kw in node.find_all(exp.Kwarg):
        if kw.this.name.lower() == "days" and isinstance(kw.expression, exp.Literal):
            out.add(int(kw.expression.this))
    return out


def _window(sel: exp.Select, bind, table: str, name: str) -> tuple[bool, set[int]]:
    """(a bound on the column exists, day counts found in those bounds)."""
    bound = False
    days: set[int] = set()
    for node in _own(sel, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ, exp.Between):
        if isinstance(node, exp.Between):
            if _is_col(_unwrap(node.this), bind, table, name):
                bound = True
                days |= _interval_days(node.args.get("low")) | _interval_days(node.args.get("high"))
            continue
        for col, other in ((node.this, node.expression), (node.expression, node.this)):
            if _is_col(_unwrap(col), bind, table, name):
                bound = True
                days |= _interval_days(other)
    return bound, days


def _divides_by_100(tree: exp.Expression) -> bool:
    for div in tree.find_all(exp.Div):
        right = _unwrap(div.expression)
        if isinstance(right, exp.Literal) and not right.is_string and float(right.this) == 100:
            return True
    return False


def _has_month_bound(tree: exp.Expression, pinned_month: str) -> bool:
    for node in tree.find_all(exp.TimestampTrunc, exp.DateTrunc):
        if "MONTH" in str(node.args.get("unit", "")).upper():
            return True
    for ext in tree.find_all(exp.Extract):
        if "MONTH" in str(ext.this).upper():
            return True
    # A literal start of the pinned month ('2026-11' or '2026-11-01'). A pinned timestamp such as
    # '2026-11-05 12:00:00+00' is NOT a month bound, so it does not match.
    start = re.compile(re.escape(pinned_month) + r"(?:-01)?")
    return any(
        isinstance(lit, exp.Literal) and lit.is_string and start.fullmatch(lit.this)
        for lit in tree.find_all(exp.Literal)
    )


# ---- flags ---------------------------------------------------------------------------------
_EMPTY: list = []


def _flag(rule: DefinitionRule, event: str, **values: object) -> Flag:
    """The dictionary's code and message for one event. Placeholders: vals, bad, days, expected."""
    spec = rule.flags[event]
    fill = {"vals": _EMPTY, "bad": _EMPTY, "days": _EMPTY, "expected": _EMPTY, **values}
    return Flag(spec.code, spec.message.format(**fill))


def _status_flags(tree, sel, bind, rule: DefinitionRule, question: str) -> list[Flag]:
    st = rule.status
    assert st is not None and rule.table is not None
    state, vals = _status_state(tree, sel, bind, rule.table, st.column)
    if state == "none" and st.implied_when_not_null is not None and _has_not_null(
        sel, bind, rule.table, st.implied_when_not_null
    ):
        # The schema ties `col IS NOT NULL` to the required status (a CHECK constraint).
        state, vals = "exact", frozenset(st.required)
    if state == "none":
        return [_flag(rule, "status_missing")]
    if state != "exact" or vals is None or vals == set(st.required):
        return []
    if st.exempt_question and _rx(st.exempt_question).search(question):
        if vals == set(st.exempt_values):
            return []  # the question asks about exactly this population
    bad = sorted(vals & set(st.excluded))
    if bad:
        return [_flag(rule, "status_excluded", bad=bad)]
    if st.scope_question and _rx(st.scope_question).search(question):
        return []  # the question narrows the population on purpose
    return [_flag(rule, "status_wrong", vals=sorted(vals))]


def _window_flags(sel, bind, rule: DefinitionRule, asked: set[int]) -> list[Flag]:
    w = rule.window
    assert w is not None and rule.table is not None
    bound, days = _window(sel, bind, rule.table, w.column)
    expected = asked or {w.default_days}
    if not bound:
        return [_flag(rule, "window_missing", expected=sorted(expected))]
    if days and days != expected:
        return [_flag(rule, "window_mismatch", days=sorted(days), expected=sorted(expected))]
    return []


def _success_flags(sel, bind, rule: DefinitionRule) -> list[Flag]:
    su = rule.success
    assert su is not None and rule.table is not None
    state = _success_state(sel, bind, rule.table, su.column)
    if state == "missing":
        return [_flag(rule, "success_missing")]
    if state == ("false" if su.required else "true"):
        return [_flag(rule, "success_wrong")]
    return []


def _check_table_rule(tree: exp.Expression, question: str, rule: DefinitionRule) -> list[Flag]:
    out: list[Flag] = []
    asked = question_days(question)
    assert rule.table is not None
    for sel in _selects(tree):
        bind = _bindings(sel)
        if not _binds(sel, rule.table):
            continue
        if rule.measure is not None:
            if rule.aggregate:
                # Revenue-style: the measure must be inside SUM(...) in this SELECT.
                sums = [
                    s
                    for s in _own(sel, exp.Sum)
                    if any(
                        _is_col(c, bind, rule.table, rule.measure) for c in s.find_all(exp.Column)
                    )
                ]
                if not sums:
                    continue
            elif not _refs(sel, bind, rule.table, rule.measure):
                continue
        if rule.status is not None:
            out += _status_flags(tree, sel, bind, rule, question)
        if rule.dollars and not CENTS_Q.search(question) and not _divides_by_100(tree):
            out.append(_flag(rule, "not_dollars"))
        if rule.success is not None:
            out += _success_flags(sel, bind, rule)
        if rule.window is not None and not _named_period(question):
            out += _window_flags(sel, bind, rule, asked)
    return out


def _check_calendar(tree: exp.Expression, rule: DefinitionRule) -> list[Flag]:
    out: list[Flag] = []
    assert rule.calendar is not None
    time_cols = [
        c
        for c in tree.find_all(exp.Column)
        if c.name.lower().endswith("_at") or "date" in c.name.lower() or c.name.lower() == "period"
    ]
    if not time_cols:
        return out  # no date filtering at all: this rule has nothing to say
    if list(tree.find_all(exp.CurrentDate, exp.CurrentTimestamp, exp.CurrentDatetime)) or any(
        f.name.lower() == "now" for f in tree.find_all(exp.Anonymous)
    ):
        out.append(_flag(rule, "uses_now"))
    if _interval_days(tree):
        out.append(_flag(rule, "rolling_window"))
    if not _has_month_bound(tree, rule.calendar.pinned_month):
        out.append(_flag(rule, "no_month_bound"))
    return out


def check_definitions(
    question: str,
    sql: str,
    *,
    sqlglot_dialect: str | None = None,
    dictionary: Dictionary | None = None,
) -> list[Flag]:
    """Flags for SQL that contradicts the agreed business definitions. Empty list = no flag.

    The rules come from `dictionary` (None: the active profile's dictionary). Silent when the
    dictionary has no checks, when the question matches no rule, when the SQL does not read the
    rule's table, and when the SQL cannot be parsed. Never changes the SQL.
    """
    if not question or not sql:
        return []
    checks = resolve_dictionary(dictionary).checks
    if not checks.definitions:
        return []
    tree = _parse(sql, sqlglot_dialect)
    if tree is None:
        return []
    flags: list[Flag] = []
    history = checks.history_question
    for rule in checks.definitions:
        if not _rx(rule.question).search(question):
            continue
        if rule.skip_question and _rx(rule.skip_question).search(question):
            continue
        if rule.history_sensitive and history and _rx(history).search(question):
            continue
        if rule.calendar is not None:
            flags += _check_calendar(tree, rule)
        else:
            flags += _check_table_rule(tree, question, rule)
    return flags
