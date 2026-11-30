"""Deterministic gates for verbalized (question, sql) pairs. No model, no database.

Each gate takes one question and its SQL and returns a reason string when the pair must be
dropped, or None when it passes. The reason names the gate and the rule, e.g.
'definition:mrr_status_set'. qfilter.py and verbalize.py count drops per reason.

Gates:
  1. definition  The question is ABOUT a business metric (MRR, revenue, open tickets, churn,
                 active users/customers, this month, big account, customers) and the SQL
                 contradicts CLAUDE.md. Also: a paraphrase that ADDS MRR/revenue wording to a
                 template question that did not have it. Rules ported from
                 scripts/audit/definition_audit.py (that script is not imported).
  2. value       Every enum/status literal in the SQL is stated in the question (value word or a
                 dictionary meaning from data/dictionaries/saas.yaml), and every enum value
                 quoted in the question is a literal in the SQL.
  3. window      'last N days/weeks/months/quarters' needs a date predicate in WHERE/HAVING/ON
                 whose amount matches N (a bare LIMIT N does not count).
  4. negation    A negated comparison (<>, !=, NOT IN) needs NULL handling stated in the question.
  5. aggregate   'request(s)' on api_requests_daily counted with COUNT, not SUM(request_count).

Regexes avoid word-boundary escapes: `_w()` builds lookaround boundaries (see 02d/02c audits).
"""

from __future__ import annotations

import functools
import re
from pathlib import Path

import sqlglot
import yaml
from sqlglot import exp

REPO = Path(__file__).resolve().parents[2]
DICTIONARY_PATH = REPO / "data" / "dictionaries" / "saas.yaml"

_WORD_CHARS = "A-Za-z0-9_"


def _w(pattern: str) -> re.Pattern[str]:
    """Case-insensitive whole-word match for an alternation (the \\b-free form)."""
    return re.compile(rf"(?<![{_WORD_CHARS}])(?:{pattern})(?![{_WORD_CHARS}])", re.IGNORECASE)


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
    "eleven": 11,
    "twelve": 12,
    "fourteen": 14,
    "twenty": 20,
    "thirty": 30,
    "sixty": 60,
    "ninety": 90,
}
_NUMBER_ALT = "|".join(NUMBER_WORDS)

# ---- gate 1: definition (question side) ----------------------------------------------------
MRR_Q = _w(r"mrr|monthly recurring revenue")
# MRR words that name a history column (subscription_events.mrr_cents_before/after), not the metric.
MRR_HISTORY_Q = _w(
    r"before|after|previous|prior|events?|history|changes?|changed|recorded|upgraded|downgraded"
)
REVENUE_Q = _w(r"revenue")
CHURN_Q = _w(r"churn\w*")
ACTIVE_USER_Q = _w(r"active (?:users?|members?)")
ACTIVE_CUST_Q = _w(r"active customers?")
OPEN_TICKET_Q = _w(r"open (?:support )?tickets?|open and pending tickets|open or pending")
THIS_MONTH_Q = _w(r"this month")
BIG_ACCOUNT_Q = _w(r"big accounts?|enterprise plans?")
CUSTOMER_Q = _w(r"customers?")
# Words that make "customers" a loose synonym for something other than organizations.
NOT_ORG_NOUN_Q = _w(r"users?|members?|people|persons?|employees?|staff|seats?|logins?")
MRR_LOST_Q = _w(r"lost|downgrad\w*|churned")
VALUE_WORDS_TOO_COMMON = frozenset(
    {"new", "other", "product", "content", "email", "pro", "lost", "won", "free", "na"}
)
GROUPING_Q = _w(
    r"each|every|breakdown|per|split|across|group|groups|grouped|grouping|"
    r"by (?:the )?(?:\w+ )?"
    r"(?:status|stage|reason|tier|method|channel|type|kind|priority|category|team|level)"
)
ALL_TIME_Q = _w(
    r"ever|all[- ]time|overall|in total|to date|so far|lifetime|"
    r"since (?:inception|launch|the beginning)"
)
DAYS_Q = re.compile(
    rf"(?<![{_WORD_CHARS}])(\d+|{_NUMBER_ALT})\s*(?:-\s*)?days?(?![{_WORD_CHARS}])", re.I
)

# ---- gate 3: window ------------------------------------------------------------------------
WINDOW_Q = re.compile(
    rf"(?<![{_WORD_CHARS}])(?:last|past|previous)\s+(\d+|{_NUMBER_ALT})\s+(?:-\s*)?"
    r"(days?|weeks?|months?|quarters?|years?)(?![A-Za-z])",
    re.IGNORECASE,
)
# Windows with no number ('this month', 'last quarter', 'since launch'): a date predicate only.
WINDOW_ANCHOR_Q = re.compile(
    r"(?<![A-Za-z])(?:(?:this|last|previous|past)\s+(?:month|quarter|year)|since)(?![A-Za-z])",
    re.IGNORECASE,
)

# ---- gate 4: negation ----------------------------------------------------------------------
NULL_Q = _w(
    r"null|missing|blank|empty|defined|specified|unset|unknown|no value|has a value|"
    r"with a value|not set"
)

# ---- gate 5: aggregate ---------------------------------------------------------------------
REQUEST_Q = _w(r"requests?")
DAY_LEVEL_Q = _w(r"days?|daily|rows?|records?|per day|each day")

# ---- gate 2: value -------------------------------------------------------------------------
QUOTED_Q = re.compile(r"(?<![A-Za-z])'([^']+)'(?![A-Za-z])|\"([^\"]+)\"")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _norm(text: str) -> str:
    """Lowercase, with underscores and hyphens read as spaces ('past_due' ~ 'past due')."""
    return " ".join(re.sub(r"[-_]", " ", text.lower()).split())


def _has_exact(needle: str, hay: str) -> bool:
    """Needle appears in hay as whole words only (no stemming)."""
    return re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", hay) is not None


def _has(needle: str, hay: str) -> bool:
    """Needle appears in hay as whole words, or as the stem of a longer word for needles of 5+
    letters ('reactivated' matches 'reactivations'; short words like 'paid' must match exactly)."""
    if re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", hay):
        return True
    stem = re.sub(r"(ed|d|s)$", "", needle)
    return len(stem) >= 5 and re.search(rf"(?<![a-z0-9]){re.escape(stem)}", hay) is not None


@functools.lru_cache(maxsize=1)
def enum_value_tables() -> dict[str, frozenset[str]]:
    """Normalised non-PII enum value -> the tables whose columns list it."""
    data = yaml.safe_load(DICTIONARY_PATH.read_text(encoding="utf-8")) or {}
    out: dict[str, set[str]] = {}
    for table_name, table in (data.get("tables") or {}).items():
        for spec in ((table or {}).get("columns") or {}).values():
            if not isinstance(spec, dict) or spec.get("pii") is True:
                continue
            for value in spec.get("values") or {}:
                out.setdefault(_norm(str(value)), set()).add(str(table_name).lower())
    return {value: frozenset(tables) for value, tables in out.items()}


@functools.lru_cache(maxsize=1)
def enum_synonyms() -> dict[str, frozenset[str]]:
    """Normalised non-PII enum value -> its accepted phrases (the value word and its meaning)."""
    data = yaml.safe_load(DICTIONARY_PATH.read_text(encoding="utf-8")) or {}
    out: dict[str, set[str]] = {}
    for table in (data.get("tables") or {}).values():
        for spec in ((table or {}).get("columns") or {}).values():
            if not isinstance(spec, dict) or spec.get("pii") is True:
                continue
            for value, meaning in (spec.get("values") or {}).items():
                phrases = out.setdefault(_norm(str(value)), {_norm(str(value))})
                phrases.add(_norm(str(meaning)))
    return {value: frozenset(p) for value, p in out.items()}


# ---- SQL helpers ---------------------------------------------------------------------------
@functools.lru_cache(maxsize=4096)
def _tree(sql: str) -> exp.Expression | None:
    try:
        return sqlglot.parse_one(sql)  # generic dialect, as in qfilter.py
    except Exception:  # the gates have nothing to check on unparseable SQL
        return None


def _selects(tree: exp.Expression) -> list[exp.Select]:
    return list(tree.find_all(exp.Select))


def _bindings(sel: exp.Select) -> dict[str, str]:
    """alias -> base table name, for the tables in this SELECT's own FROM and JOINs."""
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


def _own(sel: exp.Select, *classes: type[exp.Expression]) -> list[exp.Expression]:
    """Nodes of these classes that belong to this SELECT, not to a nested one."""
    return [n for n in sel.find_all(*classes) if n.find_ancestor(exp.Select) is sel]


def _col_is(col: exp.Expression, b: dict[str, str], table: str, name: str) -> bool:
    if not isinstance(col, exp.Column) or col.name.lower() != name:
        return False
    if col.table:
        return b.get(col.table.lower()) == table
    return table in b.values()  # unqualified: approximated as any bound table


def _conjuncts(node: exp.Expression) -> list[exp.Expression]:
    if isinstance(node, exp.And):
        return _conjuncts(node.this) + _conjuncts(node.expression)
    return [node]


def _where_conjuncts(sel: exp.Select) -> list[exp.Expression]:
    where = sel.args.get("where")
    return _conjuncts(where.this) if where is not None else []


def _literal_values(c: exp.Expression, name: str) -> set[str] | None:
    """Values a conjunct allows for column `name`, or None when the form is not understood."""
    if isinstance(c, exp.EQ):
        for col, lit in ((c.this, c.expression), (c.expression, c.this)):
            if (
                isinstance(col, exp.Column)
                and col.name.lower() == name
                and isinstance(lit, exp.Literal)
                and lit.is_string
            ):
                return {lit.this}
        return None
    if isinstance(c, exp.In) and isinstance(c.this, exp.Column) and c.this.name.lower() == name:
        items = c.expressions
        if not c.args.get("query") and all(
            isinstance(e, exp.Literal) and e.is_string for e in items
        ):
            return {e.this for e in items}
    return None


def _status_set(sel: exp.Select, b: dict[str, str], table: str, name: str = "status"):
    """('none', None) | ('exact', frozenset of values) | ('unknown', None)."""
    values: set[str] | None = None
    for c in _where_conjuncts(sel):
        if c.find(exp.Select):  # subqueries are checked as selects of their own
            continue
        if c.find(exp.Null) and c.find(exp.Is):  # IS [NOT] NULL: no status value is chosen
            continue
        if not any(_col_is(n, b, table, name) for n in c.find_all(exp.Column)):
            continue
        vals = _literal_values(c, name)
        if vals is None:
            return ("unknown", None)
        values = vals if values is None else values & vals
    if values is None:
        return ("none", None)
    return ("exact", frozenset(values))


def _has_true_flag(sel: exp.Select, b: dict[str, str], table: str, name: str) -> bool:
    for c in _where_conjuncts(sel):
        if _col_is(c, b, table, name):
            return True
        if isinstance(c, exp.EQ):
            for col, lit in ((c.this, c.expression), (c.expression, c.this)):
                if _col_is(col, b, table, name) and isinstance(lit, exp.Boolean) and lit.this:
                    return True
    return False


_UNIT_NAMES = {"day": "day", "week": "week", "month": "month", "quarter": "quarter", "year": "year"}


def _interval_amounts(node: exp.Expression) -> set[tuple[str, int]]:
    """(unit, amount) for every interval written as make_interval(...) or INTERVAL '...'."""
    out: set[tuple[str, int]] = set()
    for mi in node.find_all(exp.MakeInterval):
        for kw in mi.find_all(exp.Kwarg):
            name = kw.this.name.lower().rstrip("s")
            if name in _UNIT_NAMES and isinstance(kw.expression, exp.Literal):
                out.add((_UNIT_NAMES[name], int(kw.expression.this)))
    for iv in node.find_all(exp.Interval):
        v = iv.this
        if not isinstance(v, exp.Literal):
            continue
        m = re.fullmatch(r"\s*(\d+)\s*([A-Za-z]+)?\s*", v.this)
        if m is None:
            continue
        unit_arg = iv.args.get("unit")
        unit_text = unit_arg.name if unit_arg is not None else (m.group(2) or "")
        unit = unit_text.lower().rstrip("s")
        if unit in _UNIT_NAMES:
            out.add((_UNIT_NAMES[unit], int(m.group(1))))
    return out


def _normal_window(unit: str, amount: int) -> tuple[str, int]:
    """Days, weeks, months, quarters and years as ('day', n) or ('month', n)."""
    if unit == "week":
        return ("day", 7 * amount)
    if unit == "quarter":
        return ("month", 3 * amount)
    if unit == "year":
        return ("month", 12 * amount)
    return (unit, amount)


def _window_days(sel: exp.Select, b: dict[str, str], table: str, name: str) -> set[int]:
    """Day counts compared against column `name` anywhere in this SELECT."""
    out: set[int] = set()
    for cmp_ in _own(sel, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ):
        for col, other in ((cmp_.this, cmp_.expression), (cmp_.expression, cmp_.this)):
            if _col_is(col, b, table, name):
                out |= {n for unit, n in _interval_amounts(other) if unit == "day"}
    return out


def _count_args(cnt: exp.Count) -> tuple[bool, list[exp.Expression]]:
    arg = cnt.this
    if isinstance(arg, exp.Distinct):
        return True, list(arg.expressions)
    if arg is None or isinstance(arg, exp.Star):
        return False, []
    return False, [arg]


def _has_col(sel: exp.Select, b: dict[str, str], table: str, name: str) -> bool:
    return any(_col_is(n, b, table, name) for n in _own(sel, exp.Column))


def _touching(tree: exp.Expression, table: str, *cols: str):
    """SELECTs that bind `table` and reference one of `cols` on it (or, if none, bind it)."""
    out = []
    for sel in _selects(tree):
        b = _bindings(sel)
        if table not in b.values():
            continue
        if not cols or any(_has_col(sel, b, table, c) for c in cols):
            out.append((sel, b))
    return out


def _unit_name(node: exp.Expression) -> str:
    unit = node.args.get("unit")
    return unit.name.upper() if unit is not None else ""


# ---- gate 1: definition rules (ported from scripts/audit/definition_audit.py) --------------
def _check_mrr(tree: exp.Expression) -> list[str]:
    touching = _touching(tree, "subscriptions", "mrr_cents")
    if not touching:
        return ["mrr_source"]
    out: list[str] = []
    for sel, b in touching:
        # A total is a SUM. Ranking single subscriptions by mrr_cents (no SUM) is not the metric.
        if not any(
            _col_is(c, b, "subscriptions", "mrr_cents")
            for s in _own(sel, exp.Sum)
            for c in s.find_all(exp.Column)
        ):
            continue
        groups = sel.args.get("group")
        st, vals = _status_set(sel, b, "subscriptions")
        grouped_by_status = bool(groups) and any(
            _col_is(n, b, "subscriptions", "status") for n in groups.find_all(exp.Column)
        )
        if st == "none" and grouped_by_status:
            out.append("mrr_breakdown_all_statuses")
        elif st == "none":
            out.append("mrr_no_status_filter")
        elif st == "exact" and vals != frozenset({"active", "past_due"}):
            out.append("mrr_status_set")
    return out


def _check_revenue(tree: exp.Expression) -> list[str]:
    payments = _touching(tree, "payments")
    if not payments:
        return ["revenue_source"]  # revenue is succeeded payments; no payments read at all
    out: list[str] = []
    for sel, b in payments:
        sums = [
            s
            for s in _own(sel, exp.Sum)
            if any(_col_is(c, b, "payments", "amount_cents") for c in s.find_all(exp.Column))
        ]
        if not sums:
            continue
        st, vals = _status_set(sel, b, "payments")
        if st == "none" or (st == "exact" and vals != frozenset({"succeeded"})):
            out.append("revenue_status")
    return out


def _check_churn(tree: exp.Expression, question: str) -> list[str]:
    touching = _touching(tree, "subscriptions", "canceled_at", "status")
    if not touching:
        return [] if _touching(tree, "subscriptions") else ["churn_source"]
    out: list[str] = []
    asked = _question_days(question)
    for sel, b in touching:
        st, vals = _status_set(sel, b, "subscriptions")
        if st == "none" or (st == "exact" and vals != frozenset({"canceled"})):
            out.append("churn_status")
        if ALL_TIME_Q.search(question):
            continue
        expected = asked or {30}
        got = _window_days(sel, b, "subscriptions", "canceled_at")
        if not got:
            out.append("churn_window_missing")
        elif got != expected:
            out.append("window_vs_question" if asked else "churn_window_mismatch")
    return out


def _check_active_users(tree: exp.Expression, question: str) -> list[str]:
    touching = _touching(tree, "login_events", "user_id", "occurred_at", "success")
    if not touching:
        return ["active_user_source"]
    out: list[str] = []
    asked = _question_days(question)
    for sel, b in touching:
        if _has_col(sel, b, "login_events", "success") or _has_col(
            sel, b, "login_events", "occurred_at"
        ):
            if not _has_true_flag(sel, b, "login_events", "success"):
                out.append("active_user_no_success")
        if not ALL_TIME_Q.search(question):
            expected = asked or {7}
            got = _window_days(sel, b, "login_events", "occurred_at")
            if not got:
                out.append("active_user_no_window")
            elif got != expected:
                out.append("window_vs_question" if asked else "active_user_window")
        for cnt in _own(sel, exp.Count):
            distinct, cols = _count_args(cnt)
            if not distinct and (
                not cols or any(_col_is(c, b, "login_events", "user_id") for c in cols)
            ):
                out.append("active_user_not_distinct")
                break
    return out


def _check_active_customers(tree: exp.Expression) -> list[str]:
    out: list[str] = []
    for sel, b in _touching(tree, "subscriptions", "status", "org_id"):
        st, vals = _status_set(sel, b, "subscriptions")
        if st == "none" or (st == "exact" and vals != frozenset({"active"})):
            out.append("active_customer_status")
        for cnt in _own(sel, exp.Count):
            distinct, cols = _count_args(cnt)
            if not (distinct and any(_col_is(c, b, "subscriptions", "org_id") for c in cols)):
                out.append("active_customer_not_distinct")
                break
    return out


def _check_open_tickets(tree: exp.Expression) -> list[str]:
    touching = _touching(tree, "support_tickets")
    if not touching:
        return ["open_tickets_source"]
    out: list[str] = []
    for sel, b in touching:
        if not _has_col(sel, b, "support_tickets", "status"):
            continue
        st, vals = _status_set(sel, b, "support_tickets")
        if st == "none":
            # Status may be tested in a CASE or the SELECT list, not only in WHERE.
            literals: set[str] = set()
            for node in _own(sel, exp.EQ, exp.In):
                if isinstance(node, exp.In):
                    if _col_is(node.this, b, "support_tickets", "status"):
                        literals |= {e.this for e in node.expressions if isinstance(e, exp.Literal)}
                elif isinstance(node, exp.EQ):
                    for col, lit in ((node.this, node.expression), (node.expression, node.this)):
                        if _col_is(col, b, "support_tickets", "status") and isinstance(
                            lit, exp.Literal
                        ):
                            literals.add(lit.this)
            if (literals and literals != {"open", "pending"}) or not literals:
                out.append("open_tickets_status")
        elif st == "exact" and vals != frozenset({"open", "pending"}):
            out.append("open_tickets_status")
    return out


def _check_this_month(tree: exp.Expression) -> list[str]:
    out: list[str] = []
    if list(tree.find_all(exp.CurrentTimestamp, exp.CurrentDate, exp.CurrentDatetime)) or any(
        f.name.lower() == "now" for f in tree.find_all(exp.Anonymous)
    ):
        out.append("this_month_uses_now")
    if any(n for _unit, n in _interval_amounts(tree) if _unit == "day"):
        out.append("this_month_rolling_window")
    trunc_types = tuple(
        t for t in (getattr(exp, "TimestampTrunc", None), getattr(exp, "DateTrunc", None)) if t
    )
    truncs = list(tree.find_all(*trunc_types)) if trunc_types else []
    if not any(_unit_name(t).endswith("MONTH") for t in truncs):
        out.append("this_month_no_month_bound")
    return out


def _tier_values(tree: exp.Expression) -> set[str] | None:
    """Literal values compared with a plan tier column, or None if no tier filter at all."""
    vals: set[str] = set()
    found = False
    for node in tree.find_all(exp.EQ, exp.In):
        col = node.this
        if isinstance(col, exp.Column) and col.name.lower() in ("plan_tier", "tier"):
            found = True
            got = _literal_values(node, col.name.lower()) if isinstance(node, exp.EQ) else None
            if got is None and isinstance(node, exp.In):
                got = {e.this for e in node.expressions if isinstance(e, exp.Literal)}
            vals |= got or set()
    return vals if found else None


def _check_big_account(tree: exp.Expression) -> list[str]:
    vals = _tier_values(tree)
    if vals is None:
        return ["big_account_no_tier_filter"]
    return [] if vals == {"enterprise"} else ["big_account_tier"]


def _check_customers(tree: exp.Expression) -> list[str]:
    """'Customers' means organizations. Counting user rows under that word is a conflict."""
    for sel in _selects(tree):
        b = _bindings(sel)
        if "users" not in b.values() or "organizations" in b.values():
            continue
        for cnt in _own(sel, exp.Count):
            distinct, cols = _count_args(cnt)
            if (distinct and any(_col_is(c, b, "users", "id") for c in cols)) or (
                not distinct and not cols
            ):
                return ["customer_counted_as_users"]
    return []


def _question_days(question: str) -> set[int]:
    """Day windows the question names, e.g. 'over the last 14 days' -> {14}."""
    out: set[int] = set()
    for m in DAYS_Q.finditer(question):
        token = m.group(1).lower()
        out.add(int(token) if token.isdigit() else NUMBER_WORDS[token])
    return out


def metric_terms(question: str) -> set[str]:
    """Which metric words the question uses: 'mrr', 'revenue'."""
    terms = set()
    if MRR_Q.search(question):
        terms.add("mrr")
    if REVENUE_Q.search(question):
        terms.add("revenue")
    return terms


def definition_rules(question: str, sql: str) -> list[str]:
    """Rule names the (question, SQL) pair breaks. Empty when parse fails or nothing applies."""
    tree = _tree(sql)
    if tree is None:
        return []
    rules: list[str] = []
    if MRR_Q.search(question) and MRR_LOST_Q.search(question):
        rules += _check_mrr_lost(tree)
    if MRR_Q.search(question) and not MRR_HISTORY_Q.search(question):
        rules += _check_mrr(tree)
    elif REVENUE_Q.search(question) and not MRR_Q.search(question):
        rules += _check_revenue(tree)
    if CHURN_Q.search(question):
        rules += _check_churn(tree, question)
    if ACTIVE_USER_Q.search(question):
        rules += _check_active_users(tree, question)
    if ACTIVE_CUST_Q.search(question):
        rules += _check_active_customers(tree)
    if OPEN_TICKET_Q.search(question):
        rules += _check_open_tickets(tree)
    if THIS_MONTH_Q.search(question):
        rules += _check_this_month(tree)
    if BIG_ACCOUNT_Q.search(question):
        rules += _check_big_account(tree)
    if CUSTOMER_Q.search(question) and not NOT_ORG_NOUN_Q.search(question):
        rules += _check_customers(tree)
    return rules


def definition_reject(question: str, sql: str, template_question: str | None = None) -> str | None:
    """'definition:<rule>' when the pair contradicts a business definition, else None.

    With `template_question`, a paraphrase that adds MRR or revenue wording the template does not
    have is rejected too ('definition:added_metric_term'): the verbalizer was renaming neutral
    columns to metric names.
    """
    if template_question is not None and (metric_terms(question) - metric_terms(template_question)):
        return "definition:added_metric_term"
    rules = definition_rules(question, sql)
    return f"definition:{rules[0]}" if rules else None


# ---- gate 2: value -------------------------------------------------------------------------
def value_reject(question: str, sql: str) -> str | None:
    """Value gate. 'value:sql_literal_unstated': an enum literal in the SQL is not in the question.
    'value:quoted_value_not_in_sql': a quoted enum value in the question is not in the SQL.
    'value:question_value_not_in_sql': an enum value named unquoted in the question has no
    literal in the SQL (the reverse direction; see docs/audit/02d-noise.md, pattern P3)."""
    tree = _tree(sql)
    if tree is None:
        return None
    synonyms = enum_synonyms()
    question_norm = " ".join(_norm(question).split())
    sql_literals = {_norm(str(lit.this)) for lit in tree.find_all(exp.Literal) if lit.is_string}
    for literal in sorted(sql_literals & set(synonyms)):
        if not any(_has(phrase, question_norm) for phrase in synonyms[literal]):
            return "value:sql_literal_unstated"
    for match in QUOTED_Q.finditer(question):
        quoted = _norm(match.group(1) or match.group(2) or "")
        if quoted in synonyms and quoted not in sql_literals:
            return "value:quoted_value_not_in_sql"
    sql_tables = {t.name.lower() for t in tree.find_all(exp.Table)}
    sql_columns = " ".join(c.name.lower() for c in tree.find_all(exp.Column))
    owners = enum_value_tables()
    grouped = GROUPING_Q.search(question) is not None
    for value in sorted(synonyms):
        if value in sql_literals or value in VALUE_WORDS_TOO_COMMON:
            continue
        if not owners.get(value, frozenset()) & sql_tables:
            continue  # 'invoice' is a notification category: only check values of SQL tables
        if grouped:
            continue  # 'open, paid and void' in a breakdown: the GROUP BY column carries them
        if value.replace(" ", "_") in sql_columns:
            continue  # 'canceled' with canceled_at IS NULL: the column carries the word
        if _has_exact(value, question_norm):
            return "value:question_value_not_in_sql"
    return None


# ---- gate 3: window ------------------------------------------------------------------------
def _has_date_bound(tree: exp.Expression) -> bool:
    """A date predicate: an interval, a date_trunc bound or an ISO date, inside WHERE/HAVING/ON."""
    trunc_types = tuple(
        t for t in (getattr(exp, "TimestampTrunc", None), getattr(exp, "DateTrunc", None)) if t
    )
    for clause in tree.find_all(exp.Where, exp.Having, exp.Join):
        if clause.find(exp.Interval, exp.MakeInterval, *trunc_types):
            return True
        for lit in clause.find_all(exp.Literal):
            if lit.is_string and _ISO_DATE.match(str(lit.this)):
                return True
    return False


def window_reject(question: str, sql: str) -> str | None:
    """'window:no_date_predicate' or 'window:amount_mismatch' for windowed questions.

    'last/past/previous N days|weeks|months|quarters|years' must match a date predicate whose
    amount equals N (weeks = 7 days, quarters = 3 months, years = 12 months). 'this/last/previous
    month|quarter|year' and 'since' need a date predicate only.
    """
    m = WINDOW_Q.search(question)
    if m is None and WINDOW_ANCHOR_Q.search(question) is None:
        return None
    tree = _tree(sql)
    if tree is None:
        return None
    if not _has_date_bound(tree):
        return "window:no_date_predicate"
    if m is None:
        return None
    token = m.group(1).lower()
    amount = int(token) if token.isdigit() else NUMBER_WORDS[token]
    expected = _normal_window(m.group(2).lower().rstrip("s"), amount)
    found = {_normal_window(u, n) for u, n in _interval_amounts(tree)}
    if found and expected not in found:
        return "window:amount_mismatch"
    return None


# ---- gate 4: negation ----------------------------------------------------------------------
def _negated_nodes(tree: exp.Expression) -> list[exp.Column]:
    """Column nodes used under a negated comparison: <>, !=, NOT IN, NOT col = value."""
    nodes: list[exp.Column] = []
    for node in tree.find_all(exp.NEQ):
        nodes += [side for side in (node.this, node.expression) if isinstance(side, exp.Column)]
    for node in tree.find_all(exp.In, exp.EQ):
        if isinstance(node.parent, exp.Not) and isinstance(node.this, exp.Column):
            nodes.append(node.this)
    return nodes


def negated_columns(tree: exp.Expression) -> set[str]:
    return {col.name.lower() for col in _negated_nodes(tree)}


def _left_join_aliases(tree: exp.Expression) -> set[str]:
    """Aliases and names of tables on the nullable side of a LEFT JOIN (their columns go NULL)."""
    out: set[str] = set()
    for join in tree.find_all(exp.Join):
        if str(join.args.get("side") or "").upper() == "LEFT" and isinstance(join.this, exp.Table):
            out.add(join.this.alias_or_name.lower())
            out.add(join.this.name.lower())
    return out


def has_negated_comparison(tree: exp.Expression) -> bool:
    """True when the SQL negates a comparison at all (negation_reject applies the NULL rule)."""
    return bool(_negated_nodes(tree))


def negation_reject(question: str, sql: str) -> str | None:
    """'negation:null_unstated' when a negated comparison can see NULL and the question says
    nothing about NULL / missing values. A column can see NULL when the DDL in data/schema makes
    it nullable (any table declaring it), when it is unknown to the schema, or when it comes from
    the nullable side of a LEFT JOIN. NOT NULL columns on the inner side cannot drop rows here.
    """
    tree = _tree(sql)
    if tree is None:
        return None
    nodes = _negated_nodes(tree)
    if not nodes:
        return None
    columns = schema().columns
    left = _left_join_aliases(tree)
    can_be_null = any(
        columns.get(col.name.lower(), True) or (col.table and col.table.lower() in left)
        for col in nodes
    )
    if not can_be_null:
        return None
    return None if NULL_Q.search(question) else "negation:null_unstated"


# ---- gate 5: aggregate ---------------------------------------------------------------------
MEASURE_TABLE = "api_requests_daily"
MEASURE_COLUMN = "request_count"


def aggregate_reject(question: str, sql: str) -> str | None:
    """'aggregate:count_not_sum' when 'requests' is counted on api_requests_daily with COUNT
    (non-distinct) and never summed. Day- or row-level questions are exempt (COUNT of days)."""
    if not REQUEST_Q.search(question) or DAY_LEVEL_Q.search(question):
        return None
    tree = _tree(sql)
    if tree is None:
        return None
    for sel in _selects(tree):
        b = _bindings(sel)
        if MEASURE_TABLE not in b.values():
            continue
        counts = [c for c in _own(sel, exp.Count) if not _count_args(c)[0]]
        if not counts:
            continue
        summed = any(
            _col_is(c, b, MEASURE_TABLE, MEASURE_COLUMN)
            for s in _own(sel, exp.Sum)
            for c in s.find_all(exp.Column)
        )
        if not summed:
            return "aggregate:count_not_sum"
    return None


# ---- all gates -----------------------------------------------------------------------------
def gate_reject(
    question: str,
    sql: str,
    *,
    template_question: str | None = None,
    pattern: str | None = None,  # noqa: ARG001 (kept for callers; rules key off the SQL)
) -> str | None:
    """First failing gate's reason, in the order definition, value, window, negation, aggregate."""
    checks = (
        lambda: definition_reject(question, sql, template_question),
        lambda: value_reject(question, sql),
        lambda: window_reject(question, sql),
        lambda: negation_reject(question, sql),
        lambda: aggregate_reject(question, sql),
    )
    for check in checks:
        reason = check()
        if reason is not None:
            return reason
    return None


def all_gate_reasons(
    question: str, sql: str, template_question: str | None = None
) -> dict[str, str | None]:
    """Every gate's verdict, without short-circuit. Used for the offline drop-rate report."""
    return {
        "definition": definition_reject(question, sql, template_question),
        "value": value_reject(question, sql),
        "window": window_reject(question, sql),
        "negation": negation_reject(question, sql),
        "aggregate": aggregate_reject(question, sql),
    }


# ---- schema: nullability and identifiers (read from data/schema DDL, not from the database) ----
SCHEMA_DIR = REPO / "data" / "schema"
_CONSTRAINT_WORDS = frozenset({"check", "primary", "unique", "foreign", "constraint", "exclude"})
_COLUMN_LINE = re.compile(r"^\s*([a-z_][a-z0-9_]*)\s+[A-Za-z]")
_CREATE_TABLE = re.compile(r"^\s*CREATE TABLE\s+([a-z_][a-z0-9_]*)", re.IGNORECASE)


class Schema:
    """columns: column name -> True when nullable in any table declaring it.
    identifiers: every table and column name in the DDL (lower case)."""

    def __init__(self, columns: dict[str, bool], identifiers: frozenset[str]) -> None:
        self.columns = columns
        self.identifiers = identifiers


@functools.lru_cache(maxsize=1)
def schema() -> Schema:
    columns: dict[str, bool] = {}
    identifiers: set[str] = set()
    for path in sorted(SCHEMA_DIR.glob("*.sql")):
        in_table = False
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.split("--", 1)[0]
            created = _CREATE_TABLE.match(line)
            if created:
                in_table = True
                identifiers.add(created.group(1).lower())
                continue
            if not in_table:
                continue
            if line.strip().startswith(")"):
                in_table = False
                continue
            match = _COLUMN_LINE.match(line)
            if match is None or match.group(1).lower() in _CONSTRAINT_WORDS:
                continue
            name = match.group(1).lower()
            upper = line.upper()
            nullable = "NOT NULL" not in upper and "PRIMARY KEY" not in upper
            columns[name] = columns.get(name, False) or nullable
            identifiers.add(name)
    return Schema(columns, frozenset(identifiers))


# ---- snake_case: allowed only for output aliases in a trailing 'Columns:' clause -------------
SNAKE_TOKEN = re.compile(r"(?<![A-Za-z0-9_])(?=[A-Za-z0-9_]*[a-z])[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+")
_COLUMNS_MARK = re.compile(r"(?<![A-Za-z])Columns?:", re.IGNORECASE)


def split_columns_clause(question: str) -> tuple[str, str]:
    """(body, clause) where clause is the text after the last 'Columns:' marker, or ''."""
    marks = list(_COLUMNS_MARK.finditer(question))
    if not marks:
        return question, ""
    last = marks[-1]
    return question[: last.start()], question[last.end() :]


def sql_aliases(sql: str) -> frozenset[str]:
    tree = _tree(sql)
    if tree is None:
        return frozenset()
    return frozenset(a.alias.lower() for a in tree.find_all(exp.Alias) if a.alias)


def snake_leaks(question: str, sql: str) -> list[str]:
    """Snake_case tokens that break the rule. Outside an output alias in the trailing 'Columns:'
    clause, every snake_case token leaks. Schema table or column names never pass."""
    body, clause = split_columns_clause(question)
    leaks = set(SNAKE_TOKEN.findall(body))
    aliases = sql_aliases(sql)
    identifiers = schema().identifiers
    for token in SNAKE_TOKEN.findall(clause):
        low = token.lower()
        if low not in aliases or low in identifiers:
            leaks.add(token)
    return sorted(leaks)


def _check_mrr_lost(tree: exp.Expression) -> list[str]:
    """'MRR lost' from history is before minus after; a SUM of mrr_cents_after alone is wrong."""
    out: list[str] = []
    for sel, b in _touching(tree, "subscription_events", "mrr_cents_after"):
        if not _has_col(sel, b, "subscription_events", "mrr_cents_before"):
            out.append("mrr_lost_uses_after_only")
    return out
