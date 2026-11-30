"""Business-definition checker: FLAGS generated SQL that contradicts the agreed definitions.

The definitions are in CLAUDE.md ("Business definitions", agreed 2026-11-05). This module never
rewrites SQL and never blocks it. It returns a list of Flag objects so a caller can log, show a
warning, or count them in an eval.

Two parts per rule, both deterministic:
  1. Question side: a keyword regex decides whether the question is ABOUT the metric. If the
     question does not mention the metric, the rule is silent.
  2. SQL side: sqlglot AST checks on the SELECTs that read the relevant table. Only a clear
     contradiction is flagged. Anything the checker does not understand (CASE expressions,
     NOT IN, OR chains, filters in other SELECTs) is treated as "unknown" and NOT flagged.

Rules (code -> meaning):
  MRR          mrr_status_missing, mrr_status_includes_excluded, mrr_status_incomplete
               MRR = subscriptions.mrr_cents with status IN ('active','past_due').
  Revenue      revenue_status_missing, revenue_status_not_succeeded, revenue_not_dollars
               Revenue = payments.amount_cents with status = 'succeeded', in dollars (/ 100).
  Open tickets open_tickets_status_missing, open_tickets_status_wrong
               open = support_tickets.status IN ('open','pending').
  Churn        churn_status_missing, churn_status_wrong, churn_window_missing,
               churn_window_mismatch
               churned = status 'canceled' with canceled_at in a window (default 30 days).
  Active users active_users_success_missing, active_users_success_wrong,
               active_users_window_missing, active_users_window_mismatch
               active user = successful login (login_events.success) in last 7 days.
  This month   this_month_uses_now, this_month_rolling_window, this_month_no_month_bound
               calendar month of the pinned date (2026-11-05 UTC), not NOW() or 30 days.

Known limits (each one lowers recall, on purpose, to keep false alarms low):
  - Only SELECTs that bind the relevant table are checked. Revenue without a payments table
    is not flagged (the question might be about something else).
  - MRR and revenue rules skip questions that also talk about history ("before", "changes").
    A status filter that exists anywhere else in the query (CTE, subquery, other SELECT) makes
    a "missing" status flag silent.
  - MRR status rules are judged against the question's own scope (added 2026-11-24):
    * a churn/cancel/lost question accepts a pure status = 'canceled' filter (lost MRR);
    * any "active" word in the question silences mrr_status_incomplete (the question narrows
      the population on purpose). mrr_status_includes_excluded still fires on trialing.
  - Status breakdowns ("GROUP BY status" with no filter) are not flagged.
  - Window checks are skipped when the question names a non-day period (month, year, week,
    since, all time). Window days come only from INTERVAL / make_interval literals; a date
    literal bound counts as "a window is present" with an unknown length.
  - Not covered: plan tier (enterprise), customer = organization, distinct counting, and any
    metric not listed above.
  - Unparseable SQL returns no flags (the Guard reports parse errors, not this checker).

Dialect: pass the sqlglot dialect name of the database as sqlglot_dialect (the caller gets it
from the dialect adapter). None uses sqlglot's generic dialect, which parses these queries too.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import sqlglot
from sqlglot import exp


@dataclass(frozen=True)
class Flag:
    code: str
    message: str


# ---- question side -------------------------------------------------------------------------
MRR_Q = re.compile(r"(?<!\w)mrr(?!\w)|monthly recurring revenue", re.I)
HISTORY_Q = re.compile(
    r"(?<!\w)(before|after|previous|prior|history|changes?|changed|upgraded|downgraded|events?)(?!\w)",
    re.I,
)
REVENUE_Q = re.compile(r"(?<!\w)revenue(?!\w)", re.I)
CENTS_Q = re.compile(r"(?<!\w)cents?(?!\w)", re.I)
CHURN_Q = re.compile(r"(?<!\w)churn(?:ed|s|ing)?(?!\w)", re.I)
# A question about lost or churned revenue: the canceled rows are the population it asks about.
CHURN_CONTEXT_Q = re.compile(r"(?<!\w)(?:churn\w*|cancel\w*|lost|loss\w*|lose|losing)(?!\w)", re.I)
# The question names its own active scope ("MRR per active subscription"): a status = 'active'
# filter is then what the question asks for, not an incomplete MRR definition.
ACTIVE_SCOPE_Q = re.compile(r"(?<!\w)active(?!\w)", re.I)
ACTIVE_USER_Q = re.compile(r"(?<!\w)active users?(?!\w)", re.I)
OPEN_TICKET_Q = re.compile(r"(?<!\w)open (?:support )?tickets?(?!\w)", re.I)
THIS_MONTH_Q = re.compile(r"(?<!\w)this month(?!\w)", re.I)
# Named periods that are not "N days": the day-window checks stay silent for these.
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

CHURN_DEFAULT_DAYS = 30
ACTIVE_USER_DEFAULT_DAYS = 7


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
    tree: exp.Expression, sel: exp.Select, bind, table: str, name: str = "status"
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


def _success_state(sel: exp.Select, bind, table: str, name: str = "success") -> str:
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


_START_OF_NOV_2026 = re.compile(r"2026-11(?:-01)?")


def _has_month_bound(tree: exp.Expression) -> bool:
    for node in tree.find_all(exp.TimestampTrunc, exp.DateTrunc):
        if "MONTH" in str(node.args.get("unit", "")).upper():
            return True
    for ext in tree.find_all(exp.Extract):
        if "MONTH" in str(ext.this).upper():
            return True
    # A literal start of November 2026 ('2026-11' or '2026-11-01'). The pinned timestamp
    # '2026-11-05 12:00:00+00' is NOT a month bound, so it does not match.
    return any(
        isinstance(lit, exp.Literal) and lit.is_string and _START_OF_NOV_2026.fullmatch(lit.this)
        for lit in tree.find_all(exp.Literal)
    )


# ---- rules ---------------------------------------------------------------------------------
def _check_mrr(tree: exp.Expression, question: str) -> list[Flag]:
    out: list[Flag] = []
    churn_ctx = bool(CHURN_CONTEXT_Q.search(question))
    active_scope = bool(ACTIVE_SCOPE_Q.search(question))
    for sel in _selects(tree):
        bind = _bindings(sel)
        if not _binds(sel, "subscriptions") or not _refs(sel, bind, "subscriptions", "mrr_cents"):
            continue
        state, vals = _status_state(tree, sel, bind, "subscriptions")
        if state == "none":
            out.append(
                Flag(
                    "mrr_status_missing",
                    "MRR must filter subscriptions.status to active and past_due; no status filter",
                )
            )
        elif state == "exact" and vals is not None and vals != {"active", "past_due"}:
            if churn_ctx and vals == {"canceled"}:
                # Lost-MRR question: canceled rows are the population it asks about, so the
                # churn rule (not this one) judges the status.
                continue
            bad = sorted(vals & {"trialing", "canceled"})
            if bad:
                out.append(
                    Flag(
                        "mrr_status_includes_excluded",
                        f"MRR includes {bad}; excluded by definition",
                    )
                )
            elif not active_scope:
                out.append(
                    Flag(
                        "mrr_status_incomplete",
                        f"MRR filters status to {sorted(vals)}; definition is active and past_due",
                    )
                )
    return out


def _check_revenue(tree: exp.Expression, question: str) -> list[Flag]:
    out: list[Flag] = []
    for sel in _selects(tree):
        bind = _bindings(sel)
        if not _binds(sel, "payments"):
            continue
        sums = [
            s
            for s in _own(sel, exp.Sum)
            if any(_is_col(c, bind, "payments", "amount_cents") for c in s.find_all(exp.Column))
        ]
        if not sums:
            continue
        state, vals = _status_state(tree, sel, bind, "payments")
        if state == "none":
            out.append(
                Flag(
                    "revenue_status_missing",
                    "revenue sums payments with no status filter; definition is status succeeded",
                )
            )
        elif state == "exact" and vals is not None and vals != {"succeeded"}:
            out.append(
                Flag(
                    "revenue_status_not_succeeded",
                    f"revenue filters payments.status to {sorted(vals)}; definition is succeeded",
                )
            )
        if not CENTS_Q.search(question) and not _divides_by_100(tree):
            out.append(
                Flag(
                    "revenue_not_dollars",
                    "revenue is in cents; definition is dollars (cents / 100.0)",
                )
            )
    return out


def _check_open_tickets(tree: exp.Expression) -> list[Flag]:
    out: list[Flag] = []
    for sel in _selects(tree):
        bind = _bindings(sel)
        if not _binds(sel, "support_tickets"):
            continue
        state, vals = _status_state(tree, sel, bind, "support_tickets")
        if state == "none":
            out.append(
                Flag(
                    "open_tickets_status_missing",
                    "open tickets with no status filter; definition is status open or pending",
                )
            )
        elif state == "exact" and vals is not None and vals != {"open", "pending"}:
            out.append(
                Flag(
                    "open_tickets_status_wrong",
                    f"open tickets filter status to {sorted(vals)}; definition is open or pending",
                )
            )
    return out


def _check_churn(tree: exp.Expression, question: str) -> list[Flag]:
    out: list[Flag] = []
    asked = question_days(question)
    for sel in _selects(tree):
        bind = _bindings(sel)
        if not _binds(sel, "subscriptions"):
            continue
        state, vals = _status_state(tree, sel, bind, "subscriptions")
        if state == "none" and _has_not_null(sel, bind, "subscriptions", "canceled_at"):
            # The schema ties canceled_at IS NOT NULL to status = 'canceled' (CHECK constraint).
            state, vals = "exact", frozenset({"canceled"})
        if state == "none":
            out.append(
                Flag(
                    "churn_status_missing",
                    "churn without status = canceled; definition is canceled with canceled_at",
                )
            )
        elif state == "exact" and vals is not None and vals != {"canceled"}:
            out.append(
                Flag("churn_status_wrong", f"churn filters status to {sorted(vals)}; need canceled")
            )
        if _named_period(question):
            continue
        bound, days = _window(sel, bind, "subscriptions", "canceled_at")
        expected = asked or {CHURN_DEFAULT_DAYS}
        if not bound:
            out.append(
                Flag(
                    "churn_window_missing",
                    "no canceled_at window; definition is canceled in last "
                    f"{sorted(expected)} days",
                )
            )
        elif days and days != expected:
            out.append(
                Flag(
                    "churn_window_mismatch",
                    f"churn window {sorted(days)} days; expected {sorted(expected)} days",
                )
            )
    return out


def _check_active_users(tree: exp.Expression, question: str) -> list[Flag]:
    out: list[Flag] = []
    asked = question_days(question)
    for sel in _selects(tree):
        bind = _bindings(sel)
        if not _binds(sel, "login_events"):
            continue
        success = _success_state(sel, bind, "login_events")
        if success == "missing":
            out.append(
                Flag(
                    "active_users_success_missing",
                    "active user must be a SUCCESSFUL login; success filter missing",
                )
            )
        elif success == "false":
            out.append(
                Flag(
                    "active_users_success_wrong",
                    "active user needs success = TRUE, SQL uses FALSE",
                )
            )
        if _named_period(question):
            continue
        bound, days = _window(sel, bind, "login_events", "occurred_at")
        expected = asked or {ACTIVE_USER_DEFAULT_DAYS}
        if not bound:
            out.append(
                Flag(
                    "active_users_window_missing",
                    f"no occurred_at window; definition is last {sorted(expected)} days",
                )
            )
        elif days and days != expected:
            out.append(
                Flag(
                    "active_users_window_mismatch",
                    f"active-user window {sorted(days)} days; expected {sorted(expected)} days",
                )
            )
    return out


def _check_this_month(tree: exp.Expression) -> list[Flag]:
    out: list[Flag] = []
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
        out.append(
            Flag(
                "this_month_uses_now",
                "this month uses NOW()/CURRENT_*; definition is the pinned date's calendar month",
            )
        )
    if _interval_days(tree):
        out.append(
            Flag(
                "this_month_rolling_window",
                "this month uses a day interval; definition is the calendar month",
            )
        )
    if not _has_month_bound(tree):
        out.append(
            Flag(
                "this_month_no_month_bound",
                "this month without a calendar-month bound (date_trunc('month', ...))",
            )
        )
    return out


def check_definitions(question: str, sql: str, *, sqlglot_dialect: str | None = None) -> list[Flag]:
    """Flags for SQL that contradicts the agreed business definitions. Empty list = no flag.

    Silent when the question does not mention a metric, when the SQL does not read the metric's
    table, and when the SQL cannot be parsed. Never changes the SQL.
    """
    if not question or not sql:
        return []
    tree = _parse(sql, sqlglot_dialect)
    if tree is None:
        return []
    flags: list[Flag] = []
    if MRR_Q.search(question) and not HISTORY_Q.search(question):
        flags += _check_mrr(tree, question)
    elif REVENUE_Q.search(question) and not MRR_Q.search(question):
        flags += _check_revenue(tree, question)
    if OPEN_TICKET_Q.search(question):
        flags += _check_open_tickets(tree)
    if CHURN_Q.search(question):
        flags += _check_churn(tree, question)
    if ACTIVE_USER_Q.search(question):
        flags += _check_active_users(tree, question)
    if THIS_MONTH_Q.search(question):
        flags += _check_this_month(tree)
    return flags
