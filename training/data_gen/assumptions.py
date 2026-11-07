"""Deterministic assumption rules: derive the `assumptions` list from the SQL itself.

Usage (coverage report, read only):  python -m training.data_gen.assumptions [--path FILE]

Every rule reads the parsed SQL (sqlglot, generic dialect) and fires only when the query really
implements the definition. Nothing is inferred from the question text, so the output is a pure
function of (sql, dictionary, ref_now). Rules never name a PII column. At most MAX_ASSUMPTIONS
statements are returned, in rule priority order.
"""

from __future__ import annotations

import copy
import json
import re
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from t2sql.core.dictionary_models import Dictionary
from t2sql.retrieval.dictionary import load_dictionary

REPO_ROOT = Path(__file__).resolve().parents[2]
DICTIONARY_PATH = REPO_ROOT / "data" / "dictionaries" / "saas.yaml"
TRAIN_PATH = REPO_ROOT / "data" / "training" / "train.jsonl"

# Pinned "today" (must match t2sql.core.config.DEFAULT_REF_NOW; a test checks this).
REF_NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)

MAX_ASSUMPTIONS = 3
MAX_LENGTH = 140

MRR_TEXT = (
    "MRR = sum of mrr_cents over active and past_due subscriptions; trialing and canceled excluded."
)
REVENUE_TEXT = "Revenue = payments with status succeeded, from orders and invoices."
CHURN_TEXT = "Churned = subscription canceled, with canceled_at inside the window."
ACTIVE_USER_TEXT = "Active user = a user with a successful login in the last 7 days."
OPEN_TICKETS_TEXT = "Open tickets = status open or pending."
BIG_ACCOUNT_TEXT = "Big account = subscription on the enterprise plan."
ACTIVE_CUSTOMER_TEXT = (
    "Active customer = organization with an active subscription (past_due excluded)."
)
CUSTOMER_TEXT = "Customer = organization, counted by distinct org_id, not users."
CENTS_TEXT = "Money in cents is divided by 100 to show dollars."
NULL_EXCLUDED_TEXT = "Rows where {column} is NULL are excluded."
COALESCE_TEXT = "NULL values are counted as 0."
TIE_TEXT = "Ties are broken by id, ascending."
WINDOW_TEXT = "'Last {n} days' is counted back from {ref} UTC."
THIS_MONTH_TEXT = "'This month' means the calendar month {month} in UTC."


# --- SQL helpers -------------------------------------------------------------------------


def _table_names(tree: exp.Expression) -> set[str]:
    return {t.name.lower() for t in tree.find_all(exp.Table)}


def _column_name(node: exp.Expression | None) -> str | None:
    return node.name.lower() if isinstance(node, exp.Column) else None


def _literal_strings(nodes) -> frozenset[str] | None:
    values = []
    for node in nodes:
        if not (isinstance(node, exp.Literal) and node.is_string):
            return None
        values.append(node.this)
    return frozenset(values)


def _status_filters(tree: exp.Expression, column: str = "status") -> list[tuple[str, frozenset]]:
    """('in' | 'eq', values) for every `column IN (...)` or `column = '...'` filter in the query."""
    found: list[tuple[str, frozenset]] = []
    for node in tree.find_all(exp.In):
        if _column_name(node.this) == column:
            values = _literal_strings(node.expressions)
            if values is not None:
                found.append(("in", values))
    for node in tree.find_all(exp.EQ):
        left, right = node.this, node.expression
        if _column_name(left) == column and isinstance(right, exp.Literal) and right.is_string:
            found.append(("eq", frozenset({right.this})))
    return found


def _has_column(tree: exp.Expression, name: str) -> bool:
    return any(_column_name(c) == name for c in tree.find_all(exp.Column))


def _is_pinned(node: exp.Expression | None, ref_now: datetime) -> bool:
    """True when node is the pinned date literal (TIMESTAMPTZ '<ref>' or a bare string '<ref>')."""
    if isinstance(node, exp.Cast):
        node = node.this
    if not (isinstance(node, exp.Literal) and node.is_string):
        return False
    try:
        value = datetime.fromisoformat(node.this)
    except ValueError:
        return False
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value == ref_now


def _interval_days(node: exp.Expression) -> int | None:
    """N from make_interval(days => N) or INTERVAL 'N days', else None."""
    if isinstance(node, exp.MakeInterval):
        for kw in node.find_all(exp.Kwarg):
            if kw.name.lower() == "days" and isinstance(kw.expression, exp.Literal):
                return int(kw.expression.this)
        return None
    if isinstance(node, exp.Interval):
        unit = node.args.get("unit")
        if (
            isinstance(node.this, exp.Literal)
            and unit is not None
            and unit.name.lower().startswith("day")
            and node.this.is_string
            and node.this.this.strip().isdigit()
        ):
            return int(node.this.this.strip())
    return None


def _anchored_days(tree: exp.Expression, ref_now: datetime) -> int | None:
    """N for a look-back window written as <pinned date> - interval N days (first found).

    Windows measured from anything else (NOW(), a column, a bare number) are not anchored
    on the pinned date, so they do not count.
    """
    for node in tree.find_all(exp.Sub):
        if _is_pinned(node.this, ref_now):
            days = _interval_days(node.expression)
            if days is not None:
                return days
    return None


def _pinned_month_truncations(tree: exp.Expression, ref_now: datetime) -> bool:
    """True when date_trunc('month', <pinned date>) appears. Truncating a column does not count."""
    for node in tree.find_all(exp.DateTrunc):
        unit = node.args.get("unit")
        if unit is not None and unit.name.lower() == "month" and _is_pinned(node.this, ref_now):
            return True
    return False


def _pii_names(dictionary: Dictionary) -> frozenset[str]:
    return frozenset(col.lower() for _, col in dictionary.blocked_columns())


# --- rules (each returns a statement or None; order here is priority order) ---------------


def _mrr(tree, sql_lower, ctx):
    sums = [n for n in tree.find_all(exp.Sum) if _column_name(n.this) == "mrr_cents"]
    if not sums or "subscriptions" not in _table_names(tree):
        return None
    if ("in", frozenset({"active", "past_due"})) in _status_filters(tree):
        return MRR_TEXT
    return None


def _revenue(tree, sql_lower, ctx):
    if "payments" not in _table_names(tree):
        return None
    sums = [n for n in tree.find_all(exp.Sum) if _column_name(n.this) == "amount_cents"]
    if sums and ("eq", frozenset({"succeeded"})) in _status_filters(tree):
        return REVENUE_TEXT
    return None


def _churn(tree, sql_lower, ctx):
    if "subscriptions" in _table_names(tree) and _has_column(tree, "canceled_at"):
        if ("eq", frozenset({"canceled"})) in _status_filters(tree):
            return CHURN_TEXT
    return None


def _active_user(tree, sql_lower, ctx):
    if "login_events" not in _table_names(tree) or not _has_column(tree, "success"):
        return None
    if _anchored_days(tree, ctx["ref_now"]) == 7:
        return ACTIVE_USER_TEXT
    return None


def _open_tickets(tree, sql_lower, ctx):
    if "support_tickets" in _table_names(tree):
        if ("in", frozenset({"open", "pending"})) in _status_filters(tree):
            return OPEN_TICKETS_TEXT
    return None


def _big_account(tree, sql_lower, ctx):
    if "subscriptions" not in _table_names(tree):
        return None
    for node in tree.find_all(exp.EQ):
        if _column_name(node.this) == "plan_tier" and isinstance(node.expression, exp.Literal):
            if node.expression.this == "enterprise":
                return BIG_ACCOUNT_TEXT
    return None


def _active_customer(tree, sql_lower, ctx):
    if "subscriptions" not in _table_names(tree) or not _counts_distinct_org(tree):
        return None
    if ("eq", frozenset({"active"})) in _status_filters(tree):
        return ACTIVE_CUSTOMER_TEXT
    return None


def _counts_distinct_org(tree) -> bool:
    return any(
        len(node.expressions) == 1 and _column_name(node.expressions[0]) == "org_id"
        for node in tree.find_all(exp.Distinct)
        if isinstance(node.parent, exp.Count)
    )


def _customer(tree, sql_lower, ctx):
    return CUSTOMER_TEXT if _counts_distinct_org(tree) else None


def _window(tree, sql_lower, ctx):
    days = _anchored_days(tree, ctx["ref_now"])
    if days is None:
        return None
    return WINDOW_TEXT.format(n=days, ref=_fmt_ref(ctx["ref_now"]))


def _this_month(tree, sql_lower, ctx):
    if _pinned_month_truncations(tree, ctx["ref_now"]):
        return THIS_MONTH_TEXT.format(month=ctx["ref_now"].strftime("%B %Y"))
    return None


def _cents(tree, sql_lower, ctx):
    for node in tree.find_all(exp.Div):
        divisor = node.expression
        if not isinstance(divisor, exp.Literal) or divisor.is_string:
            continue
        if float(divisor.this) != 100.0:
            continue
        if any(c.name.lower().endswith("_cents") for c in node.this.find_all(exp.Column)):
            return CENTS_TEXT
    return None


def _null_handling(tree, sql_lower, ctx):
    pii = ctx["pii"]
    for node in tree.find_all(exp.Not):
        inner = node.this
        if isinstance(inner, exp.Is) and isinstance(inner.expression, exp.Null):
            column = _column_name(inner.this)
            if column and column not in pii:
                return NULL_EXCLUDED_TEXT.format(column=column)
    for node in tree.find_all(exp.Coalesce):
        second = node.expressions[0] if node.expressions else None
        if isinstance(second, exp.Literal) and not second.is_string and second.this == "0":
            return COALESCE_TEXT
    return None


def _tie_break(tree, sql_lower, ctx):
    if ctx["question_names_tiebreak"]:
        return None
    order = tree.args.get("order")
    if order is None:
        return None
    for key in order.expressions[1:]:
        if _column_name(key.this) == "id" and not key.args.get("desc"):
            return TIE_TEXT
    return None


RULES = (
    _mrr,
    _revenue,
    _churn,
    _active_user,
    _open_tickets,
    _big_account,
    _active_customer,
    _customer,
    _window,
    _this_month,
    _cents,
    _null_handling,
    _tie_break,
)


def _question_names_tiebreak(question: str) -> bool:
    """True when the question already spells out the ordering ("by X then by Y") or names id.

    The id tie-break is then visible in the wording, so no assumption is needed.
    """
    return bool(re.search(r"\bthen\s+by\b|\bid\b", question or "", re.IGNORECASE))


def _fmt_ref(ref_now: datetime) -> str:
    return ref_now.astimezone(UTC).strftime("%Y-%m-%d %H:%M")


def assumptions_for(
    sql: str,
    question: str,
    dictionary: Dictionary,
    ref_now: datetime = REF_NOW,
) -> list[str]:
    """Assumption statements the SQL implies. The question is used only to skip the tie-break
    rule when its wording already shows the ordering (see _question_names_tiebreak).
    """
    if not sql or not sql.strip():
        return []
    try:
        tree = sqlglot.parse_one(sql)
    except SqlglotError:
        return []
    ctx = {
        "ref_now": ref_now,
        "pii": _pii_names(dictionary),
        "question_names_tiebreak": _question_names_tiebreak(question),
    }
    sql_lower = sql.lower()
    out: list[str] = []
    for rule in RULES:
        text = rule(tree, sql_lower, ctx)
        if text is None or text in out:
            continue
        if len(text) > MAX_LENGTH:
            continue
        if _mentions_pii(text, ctx["pii"]):
            continue
        out.append(text)
        if len(out) == MAX_ASSUMPTIONS:
            break
    return out


def _mentions_pii(text: str, pii: frozenset[str]) -> bool:
    words = set(re.findall(r"[a-z_]+", text.lower()))
    return bool(words & pii)


def with_assumptions(
    row: dict,
    dictionary: Dictionary | None = None,
    ref_now: datetime = REF_NOW,
) -> dict:
    """Return a copy of a messages-format row whose assistant JSON carries derived assumptions.

    Only the `assumptions` value of the final assistant message changes. The JSON is written the
    way training/data_gen/build_dataset.py writes it (json.dumps, ensure_ascii=False), keeping the
    key order already in the row. Rows without a SQL answer (abstentions) are returned unchanged.
    """
    dictionary = dictionary or load_dictionary(DICTIONARY_PATH)
    out = copy.deepcopy(row)
    messages = out.get("messages") or []
    if not messages or messages[-1].get("role") != "assistant":
        return out
    try:
        answer = json.loads(messages[-1]["content"])
    except (TypeError, json.JSONDecodeError):
        return out
    if not isinstance(answer, dict) or not answer.get("sql"):
        return out
    question = next(
        (m.get("content", "") for m in reversed(messages[:-1]) if m.get("role") == "user"), ""
    )
    derived = assumptions_for(answer["sql"], question, dictionary, ref_now)
    if answer.get("assumptions") == derived:
        return out
    answer["assumptions"] = derived
    messages[-1]["content"] = json.dumps(answer, ensure_ascii=False)
    return out


def coverage(rows: list[dict], dictionary: Dictionary | None = None) -> tuple[Counter, Counter]:
    """Count rows by number of assumptions, and the assumption strings they carry."""
    dictionary = dictionary or load_dictionary(DICTIONARY_PATH)
    by_count: Counter = Counter()
    by_text: Counter = Counter()
    for row in rows:
        derived = with_assumptions(row, dictionary)["messages"][-1]["content"]
        answer = json.loads(derived)
        if not answer.get("sql"):
            continue
        by_count[len(answer["assumptions"])] += 1
        by_text.update(answer["assumptions"])
    return by_count, by_text


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--path", type=Path, default=TRAIN_PATH)
    args = parser.parse_args(argv)
    rows = [json.loads(line) for line in args.path.read_text(encoding="utf-8").splitlines() if line]
    by_count, by_text = coverage(rows)
    total = sum(by_count.values())
    print(f"rows with SQL: {total} (of {len(rows)} total) from {args.path}")
    for n in range(MAX_ASSUMPTIONS + 1):
        count = by_count.get(n, 0)
        share = 100.0 * count / total if total else 0.0
        print(f"  {n} assumption(s): {count:5d}  ({share:5.1f}%)")
    print("top 10 assumption strings:")
    for text, count in by_text.most_common(10):
        print(f"  {count:5d}  {text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
