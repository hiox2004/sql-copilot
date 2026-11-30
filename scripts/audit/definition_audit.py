"""Definition-conflict audit: do training rows contradict the business definitions?

The definitions live in CLAUDE.md ("Business definitions") and data/dictionaries/saas.yaml.
The model sees them in the prompt, so a training row whose SQL contradicts a definition teaches
it to ignore the prompt.

Each rule has two deterministic parts:
  1. Question side: a keyword rule decides whether the question is ABOUT the metric. Exclusions
     keep look-alikes out (e.g. "MRR before a subscription event" is a history column).
  2. SQL side: sqlglot AST checks (status sets, day windows, DISTINCT counting, source tables).
     A row is a conflict when both parts hold.

Read-only. Reads data/training/arms/A1..A3/train.jsonl and data/training/pool.jsonl.
Writes one JSON line per (row, rule) finding.

Usage: python scripts/audit/definition_audit.py [--out PATH] [--summary-json PATH]
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path

import sqlglot
import yaml
from sqlglot import exp

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from t2sql.dialects import get_dialect  # noqa: E402

_PROFILE = yaml.safe_load((ROOT / "data" / "profiles" / "saas.yaml").read_text(encoding="utf-8"))
DIALECT = get_dialect(_PROFILE["dialect"]).sqlglot_name

ARMS = ("A1", "A2", "A3")
DEFAULT_OUT = ROOT / "data" / "training" / "definition_conflicts.jsonl"

# ---- question side -------------------------------------------------------------------------
MRR_Q = re.compile(r"\bmrr\b|monthly recurring revenue", re.I)
# MRR words that name a history column (subscription_events.mrr_cents_before/after), not the metric.
MRR_HISTORY_Q = re.compile(
    r"\b(before|after|previous|prior|events?|history|changes?|changed|recorded|upgraded|"
    r"downgraded)\b",
    re.I,
)
REVENUE_Q = re.compile(r"\brevenue\b", re.I)
CHURN_Q = re.compile(r"\bchurn\w*", re.I)
ACTIVE_USER_Q = re.compile(r"\bactive (?:users?|members?)\b", re.I)
ACTIVE_CUST_Q = re.compile(r"\bactive customers?\b", re.I)
OPEN_TICKET_Q = re.compile(
    r"\bopen (?:support )?tickets?\b|\bopen and pending tickets\b|\bopen or pending\b", re.I
)
THIS_MONTH_Q = re.compile(r"\bthis month\b", re.I)
BIG_ACCOUNT_Q = re.compile(r"\bbig accounts?\b|\benterprise plans?\b", re.I)
CUSTOMER_Q = re.compile(r"\bcustomers?\b", re.I)
# Words that make "customers" a loose synonym for something other than organizations.
NOT_ORG_NOUN_Q = re.compile(
    r"\b(users?|members?|people|persons?|employees?|staff|seats?|logins?)\b", re.I
)
ALL_TIME_Q = re.compile(
    r"\b(ever|all[- ]time|overall|in total|to date|so far|lifetime|"
    r"since (?:inception|launch|the beginning))\b",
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
DAYS_Q = re.compile(r"\b(\d+|" + "|".join(NUMBER_WORDS) + r")\s*(?:-\s*)?days?\b", re.I)


def question_days(question: str) -> set[int]:
    """Day windows the question names, e.g. 'over the last 14 days' -> {14}."""
    out = set()
    for m in DAYS_Q.finditer(question):
        token = m.group(1).lower()
        out.add(int(token) if token.isdigit() else NUMBER_WORDS[token])
    return out


# ---- SQL helpers ---------------------------------------------------------------------------
def selects(tree: exp.Expression) -> list[exp.Select]:
    return list(tree.find_all(exp.Select))


def bindings(sel: exp.Select) -> dict[str, str]:
    """alias -> base table name, for the tables in this SELECT's own FROM and JOINs."""
    sources = []
    from_clause = sel.args.get("from_") or sel.args.get("from")  # key name varies by sqlglot
    if from_clause is not None:
        sources.append(from_clause.this)
    sources += [j.this for j in (sel.args.get("joins") or [])]
    out: dict[str, str] = {}
    for s in sources:
        if isinstance(s, exp.Table):
            out[s.alias_or_name.lower()] = s.name.lower()
            out[s.name.lower()] = s.name.lower()
    return out


def base_tables(sel: exp.Select) -> set[str]:
    return set(bindings(sel).values())


def own(sel: exp.Select, *classes) -> list[exp.Expression]:
    """Nodes of these classes that belong to this SELECT, not to a nested one."""
    return [n for n in sel.find_all(*classes) if n.find_ancestor(exp.Select) is sel]


def targets_of(col: exp.Column, b: dict[str, str]) -> set[str]:
    if col.table:
        t = b.get(col.table.lower())
        return {t} if t else set()
    # Unqualified column: approximated as belonging to any bound table (ambiguity ignored).
    return set(b.values())


def col_is(col: exp.Expression, b: dict[str, str], table: str, name: str) -> bool:
    return isinstance(col, exp.Column) and col.name.lower() == name and table in targets_of(col, b)


def conjuncts(node: exp.Expression) -> list[exp.Expression]:
    if isinstance(node, exp.And):
        return conjuncts(node.this) + conjuncts(node.expression)
    return [node]


def where_conjuncts(sel: exp.Select) -> list[exp.Expression]:
    where = sel.args.get("where")
    return conjuncts(where.this) if where is not None else []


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


def status_set(sel: exp.Select, b: dict[str, str], table: str, name: str = "status"):
    """('none', None) | ('exact', frozenset of values) | ('unknown', None)."""
    values: set[str] | None = None
    for c in where_conjuncts(sel):
        if c.find(exp.Select):  # subqueries are checked as selects of their own
            continue
        if not any(col_is(n, b, table, name) for n in c.find_all(exp.Column)):
            continue
        vals = _literal_values(c, name)
        if vals is None:
            return ("unknown", None)
        values = vals if values is None else values & vals
    if values is None:
        return ("none", None)
    return ("exact", frozenset(values))


def has_true_flag(sel: exp.Select, b: dict[str, str], table: str, name: str) -> bool:
    for c in where_conjuncts(sel):
        if col_is(c, b, table, name):
            return True
        if isinstance(c, exp.EQ):
            for col, lit in ((c.this, c.expression), (c.expression, c.this)):
                if col_is(col, b, table, name) and isinstance(lit, exp.Boolean) and lit.this:
                    return True
    return False


def interval_days(node: exp.Expression) -> set[int]:
    """Day counts written as make_interval(days => N) or INTERVAL 'N days' under node."""
    out: set[int] = set()
    for mi in node.find_all(exp.MakeInterval):
        for kw in mi.find_all(exp.Kwarg):
            if kw.this.name.lower() == "days" and isinstance(kw.expression, exp.Literal):
                out.add(int(kw.expression.this))
    for iv in node.find_all(exp.Interval):
        v = iv.this
        if not isinstance(v, exp.Literal):
            continue
        m = re.fullmatch(r"\s*(\d+)\s*(?:days?)?\s*", v.this, re.I)
        unit = iv.args.get("unit")
        unit_name = unit.name.upper() if unit is not None else ""
        if m and (unit_name.startswith("DAY") or re.search(r"day", v.this, re.I)):
            out.add(int(m.group(1)))
    return out


def window_days(sel: exp.Select, b: dict[str, str], table: str, name: str) -> set[int]:
    """Day counts compared against column `name` anywhere in this SELECT (WHERE or FILTER)."""
    out: set[int] = set()
    for cmp_ in own(sel, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ):
        for col, other in ((cmp_.this, cmp_.expression), (cmp_.expression, cmp_.this)):
            if col_is(col, b, table, name):
                out |= interval_days(other)
    return out


def count_args(cnt: exp.Count) -> tuple[bool, list[exp.Expression]]:
    arg = cnt.this
    if isinstance(arg, exp.Distinct):
        return True, list(arg.expressions)
    if arg is None or isinstance(arg, exp.Star):
        return False, []
    return False, [arg]


def has_col(sel: exp.Select, b: dict[str, str], table: str, name: str) -> bool:
    return any(col_is(n, b, table, name) for n in own(sel, exp.Column))


def _touching(tree: exp.Expression, table: str, *cols: str):
    """SELECTs that bind `table` and reference one of `cols` on it (or, if none, bind it)."""
    out = []
    for sel in selects(tree):
        b = bindings(sel)
        if table not in b.values():
            continue
        if not cols or any(has_col(sel, b, table, c) for c in cols):
            out.append((sel, b))
    return out


# ---- rules ---------------------------------------------------------------------------------
Finding = tuple[str, str, str]  # (metric, rule, reason)


def check_mrr(tree: exp.Expression) -> list[Finding]:
    out: list[Finding] = []
    touching = _touching(tree, "subscriptions", "mrr_cents")
    if not touching:
        return [("mrr", "mrr_source", "MRR question but SQL does not sum subscriptions.mrr_cents")]
    for sel, b in touching:
        # A total is a SUM. Ranking single subscriptions by mrr_cents (no SUM) is not the metric.
        if not any(
            col_is(c, b, "subscriptions", "mrr_cents")
            for s in own(sel, exp.Sum)
            for c in s.find_all(exp.Column)
        ):
            continue
        groups = sel.args.get("group")
        st, vals = status_set(sel, b, "subscriptions")
        grouped_by_status = bool(groups) and any(
            col_is(n, b, "subscriptions", "status") for n in groups.find_all(exp.Column)
        )
        if st == "none" and grouped_by_status:
            out.append(
                (
                    "mrr",
                    "mrr_breakdown_all_statuses",
                    "MRR broken down by status with no filter: trialing and canceled rows shown as MRR",  # noqa: E501
                )
            )
        elif st == "none":
            out.append(
                (
                    "mrr",
                    "mrr_no_status_filter",
                    "MRR sums mrr_cents with no status filter; definition is status active or past_due",  # noqa: E501
                )
            )
        elif st == "exact" and vals != frozenset({"active", "past_due"}):
            out.append(
                (
                    "mrr",
                    "mrr_status_set",
                    f"MRR filters status to {sorted(vals)}; definition is exactly active + past_due",  # noqa: E501
                )
            )
    return out


def check_revenue(tree: exp.Expression) -> list[Finding]:
    out: list[Finding] = []
    payments = _touching(tree, "payments")
    if not payments:
        # Any SQL that never reads payments cannot be the revenue definition (succeeded payments).
        return [
            (
                "revenue",
                "revenue_source",
                "revenue computed without payments; definition is succeeded payments only",
            )
        ]
    for sel, b in payments:
        sums = [
            s
            for s in own(sel, exp.Sum)
            if any(col_is(c, b, "payments", "amount_cents") for c in s.find_all(exp.Column))
        ]
        if not sums:
            continue
        st, vals = status_set(sel, b, "payments")
        if st == "none":
            out.append(
                (
                    "revenue",
                    "revenue_status",
                    "revenue sums payments with no status filter; definition is status succeeded",
                )
            )
        elif st == "exact" and vals != frozenset({"succeeded"}):
            out.append(
                (
                    "revenue",
                    "revenue_status",
                    f"revenue filters payments status to {sorted(vals)}; definition is succeeded",
                )
            )
    return out


def check_churn(tree: exp.Expression, question: str) -> list[Finding]:
    touching = _touching(tree, "subscriptions", "canceled_at", "status")
    if not touching:
        if _touching(tree, "subscriptions"):
            return []
        return [
            (
                "churn",
                "churn_source",
                "churn question but SQL does not read subscriptions (churn = canceled subscriptions)",  # noqa: E501
            )
        ]
    out: list[Finding] = []
    asked = question_days(question)
    for sel, b in touching:
        st, vals = status_set(sel, b, "subscriptions")
        if st == "none":
            out.append(
                (
                    "churn",
                    "churn_status",
                    "churn without status = canceled; definition is status canceled plus canceled_at window",  # noqa: E501
                )
            )
        elif st == "exact" and vals != frozenset({"canceled"}):
            out.append(
                (
                    "churn",
                    "churn_status",
                    f"churn filters status to {sorted(vals)}; definition is canceled",
                )
            )
        if ALL_TIME_Q.search(question):
            continue
        expected = asked or {30}
        got = window_days(sel, b, "subscriptions", "canceled_at")
        if not got:
            out.append(
                (
                    "churn",
                    "churn_window_missing",
                    f"no canceled_at window; definition is canceled within {sorted(expected)} days",
                )
            )
        elif got != expected:
            kind = "window_vs_question" if asked else "churn_window_mismatch"
            out.append(
                ("churn", kind, f"SQL window {sorted(got)} days, expected {sorted(expected)} days")
            )
    return out


def check_active_users(tree: exp.Expression, question: str) -> list[Finding]:
    touching = _touching(tree, "login_events", "user_id", "occurred_at", "success")
    if not touching:
        return [
            (
                "active_users",
                "active_user_source",
                "active-user question but SQL does not read login_events",
            )
        ]
    out: list[Finding] = []
    asked = question_days(question)
    for sel, b in touching:
        if has_col(sel, b, "login_events", "success") or has_col(
            sel, b, "login_events", "occurred_at"
        ):
            if not has_true_flag(sel, b, "login_events", "success"):
                out.append(
                    (
                        "active_users",
                        "active_user_no_success",
                        "active user must be a SUCCESSFUL login; success filter missing",
                    )
                )
        if not ALL_TIME_Q.search(question):
            expected = asked or {7}
            got = window_days(sel, b, "login_events", "occurred_at")
            if not got:
                out.append(
                    (
                        "active_users",
                        "active_user_no_window",
                        f"no occurred_at window; definition is last {sorted(expected)} days",
                    )
                )
            elif got != expected:
                kind = "window_vs_question" if asked else "active_user_window"
                out.append(
                    (
                        "active_users",
                        kind,
                        f"SQL window {sorted(got)} days, expected {sorted(expected)} days",
                    )
                )
        for cnt in own(sel, exp.Count):
            distinct, cols = count_args(cnt)
            if not distinct and (
                not cols or any(col_is(c, b, "login_events", "user_id") for c in cols)
            ):
                out.append(
                    (
                        "active_users",
                        "active_user_not_distinct",
                        "active users counted without DISTINCT user_id",
                    )
                )
                break
    return out


def check_active_customers(tree: exp.Expression) -> list[Finding]:
    touching = _touching(tree, "subscriptions", "status", "org_id")
    out: list[Finding] = []
    for sel, b in touching:
        st, vals = status_set(sel, b, "subscriptions")
        if st == "none" and has_col(sel, b, "subscriptions", "status"):
            out.append(
                (
                    "active_customers",
                    "active_customer_status",
                    "active customers without status = active; past_due is not an active customer",
                )
            )
        elif st == "none":
            out.append(
                (
                    "active_customers",
                    "active_customer_status",
                    "active customers with no status filter; definition is status active",
                )
            )
        elif st == "exact" and vals != frozenset({"active"}):
            out.append(
                (
                    "active_customers",
                    "active_customer_status",
                    f"active customers filter status to {sorted(vals)}; definition is active only",
                )
            )
        for cnt in own(sel, exp.Count):
            distinct, cols = count_args(cnt)
            if not (distinct and any(col_is(c, b, "subscriptions", "org_id") for c in cols)):
                out.append(
                    (
                        "active_customers",
                        "active_customer_not_distinct",
                        "customers counted without COUNT(DISTINCT org_id)",
                    )
                )
                break
    return out


def check_open_tickets(tree: exp.Expression) -> list[Finding]:
    touching = _touching(tree, "support_tickets")
    if not touching:
        return [
            ("open_tickets", "open_tickets_source", "open tickets question, no support_tickets")
        ]
    out: list[Finding] = []
    for sel, b in touching:
        if not has_col(sel, b, "support_tickets", "status"):
            continue
        st, vals = status_set(sel, b, "support_tickets")
        if st == "none":
            # Status may be tested in a CASE or the SELECT list, not only in WHERE: use every literal.  # noqa: E501
            literals = set()
            for node in own(sel, exp.EQ, exp.In):
                if isinstance(node, exp.In):
                    if col_is(node.this, b, "support_tickets", "status"):
                        literals |= {e.this for e in node.expressions if isinstance(e, exp.Literal)}
                elif isinstance(node, exp.EQ):
                    for col, lit in ((node.this, node.expression), (node.expression, node.this)):
                        if col_is(col, b, "support_tickets", "status") and isinstance(
                            lit, exp.Literal
                        ):
                            literals.add(lit.this)
            if literals and literals != {"open", "pending"}:
                out.append(
                    (
                        "open_tickets",
                        "open_tickets_status",
                        f"open tickets test status {sorted(literals)}; definition is open or pending",  # noqa: E501
                    )
                )
            elif not literals:
                out.append(
                    (
                        "open_tickets",
                        "open_tickets_status",
                        "open tickets with no status filter; definition is status open or pending",
                    )
                )
        elif st == "exact" and vals != frozenset({"open", "pending"}):
            out.append(
                (
                    "open_tickets",
                    "open_tickets_status",
                    f"open tickets filter status to {sorted(vals)}; definition is open or pending",
                )
            )
    return out


def check_this_month(tree: exp.Expression) -> list[Finding]:
    out: list[Finding] = []
    if list(tree.find_all(exp.CurrentTimestamp, exp.CurrentDate, exp.CurrentDatetime)) or any(
        f.name.lower() == "now" for f in tree.find_all(exp.Anonymous)
    ):
        out.append(
            (
                "this_month",
                "this_month_uses_now",
                "this month uses NOW()/CURRENT_*; definition is the pinned date's calendar month",
            )
        )
    # The month's upper bound (date_trunc(...) + INTERVAL '1 month') is fine; day windows are not.
    if interval_days(tree):
        out.append(
            (
                "this_month",
                "this_month_rolling_window",
                "this month uses an interval (rolling window); definition is the calendar month",
            )
        )
    has_month = any(
        str(t.args.get("unit", "")).upper().endswith("MONTH")
        for t in tree.find_all(exp.TimestampTrunc)
    )
    if not has_month:
        out.append(
            (
                "this_month",
                "this_month_no_month_bound",
                "this month without date_trunc('month', ...) bound",
            )
        )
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


def check_big_account(tree: exp.Expression) -> list[Finding]:
    vals = _tier_values(tree)
    if vals is None:
        return [
            (
                "big_account",
                "big_account_no_tier_filter",
                "big account = enterprise plan, but the SQL has no plan tier filter",
            )
        ]
    if vals != {"enterprise"}:
        return [
            (
                "big_account",
                "big_account_tier",
                f"big account filters plan tier to {sorted(vals)}; definition is enterprise",
            )
        ]
    return []


def check_customers(tree: exp.Expression, question: str) -> list[Finding]:
    """'Customers' means organizations. Counting user rows under that word is a conflict."""
    out: list[Finding] = []
    for sel in selects(tree):
        b = bindings(sel)
        if "users" not in b.values() or "organizations" in b.values():
            continue
        for cnt in own(sel, exp.Count):
            distinct, cols = count_args(cnt)
            if (distinct and any(col_is(c, b, "users", "id") for c in cols)) or (
                not distinct and not cols
            ):
                out.append(
                    (
                        "customer",
                        "customer_counted_as_users",
                        "customers counted from the users table; customer = organization",
                    )
                )
                return out
    return out


def audit_question(question: str, sql: str) -> tuple[list[Finding], bool]:
    """All definition findings for one (question, SQL) pair. Second value: SQL parsed."""
    try:
        tree = sqlglot.parse_one(sql, read=DIALECT)
    except sqlglot.errors.SqlglotError:
        return [], False
    findings: list[Finding] = []
    if MRR_Q.search(question) and not MRR_HISTORY_Q.search(question):
        findings += check_mrr(tree)
    elif REVENUE_Q.search(question) and not MRR_Q.search(question):
        findings += check_revenue(tree)
    if CHURN_Q.search(question):
        findings += check_churn(tree, question)
    if ACTIVE_USER_Q.search(question):
        findings += check_active_users(tree, question)
    if ACTIVE_CUST_Q.search(question):
        findings += check_active_customers(tree)
    if OPEN_TICKET_Q.search(question):
        findings += check_open_tickets(tree)
    if THIS_MONTH_Q.search(question):
        findings += check_this_month(tree)
    if BIG_ACCOUNT_Q.search(question):
        findings += check_big_account(tree)
    if CUSTOMER_Q.search(question) and not NOT_ORG_NOUN_Q.search(question):
        findings += check_customers(tree, question)
    return findings, True


# ---- loading -------------------------------------------------------------------------------
def load_rows() -> list[dict]:
    """Every row from the three arms and the pool, normalised to one shape."""
    rows: list[dict] = []
    for arm in ARMS:
        path = ROOT / "data" / "training" / "arms" / arm / "train.jsonl"
        with path.open(encoding="utf-8") as fh:
            for i, line in enumerate(fh):
                rec = json.loads(line)
                user = rec["messages"][1]["content"]
                question = (
                    user.split("## Question\n", 1)[1].strip() if "## Question\n" in user else ""
                )
                # The target is the LAST assistant turn (repair rows carry a broken first try).
                sql = json.loads(rec["messages"][-1]["content"])["sql"]
                meta = rec.get("meta", {})
                rows.append(
                    {
                        "src": arm,
                        "row_index": i,
                        "template": meta.get("template", ""),
                        "kind": meta.get("kind", ""),
                        "question": question,
                        "sql": sql,
                    }
                )
    with (ROOT / "data" / "training" / "pool.jsonl").open(encoding="utf-8") as fh:
        for i, line in enumerate(fh):
            rec = json.loads(line)
            rows.append(
                {
                    "src": "pool",
                    "row_index": i,
                    "template": rec.get("template", ""),
                    "kind": rec.get("pattern", ""),
                    "question": rec["question"],
                    "sql": rec["sql"],
                }
            )
    return rows


def run(rows: list[dict]) -> tuple[list[dict], dict]:
    records: list[dict] = []
    stats: dict = {
        "rows": collections.Counter(),
        "parse_errors": collections.Counter(),
        "flagged_rows": collections.Counter(),
        "metric_rows": collections.Counter(),
        "rule_hits": collections.Counter(),
    }
    for r in rows:
        stats["rows"][r["src"]] += 1
        findings, parsed = audit_question(r["question"], r["sql"])
        if not parsed:
            stats["parse_errors"][r["src"]] += 1
            continue
        if findings:
            stats["flagged_rows"][r["src"]] += 1
        seen_metrics = set()
        for metric, rule, reason in findings:
            seen_metrics.add(metric)
            stats["rule_hits"][f"{r['src']}:{rule}"] += 1
            records.append(
                {
                    "arm": r["src"],
                    "row_index": r["row_index"],
                    "template": r["template"],
                    "question": r["question"],
                    "sql": r["sql"],
                    "rule": rule,
                    "metric": metric,
                    "reason": reason,
                }
            )
        for m in seen_metrics:
            stats["metric_rows"][f"{r['src']}:{m}"] += 1
    return records, {k: dict(v) for k, v in stats.items()}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--summary-json", type=Path, default=None)
    args = ap.parse_args(argv)
    rows = load_rows()
    records, stats = run(rows)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8", newline="\n") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    text = json.dumps(stats, indent=2, sort_keys=True)
    if args.summary_json:
        args.summary_json.write_text(text + "\n", encoding="utf-8")
    print(text)
    print(f"wrote {len(records)} findings to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
