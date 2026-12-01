"""SQL-first question generator: one verified SQL -> 4 natural questions (local model only).

Usage:
  python -m training.data_gen.verbalize --input PATH [--output PATH] [--limit N]
                                        [--model-label NAME] [--seed N]

Input: JSONL of verified records {sql, tables, pattern, question?, degenerate?}. The SQL is
already verified (executed by the pipeline), so the question is written FROM the SQL, which keeps
the label right. Records flagged `degenerate` are skipped (pass-through support only).
Output: data/training/verbalized.jsonl rows {sql, tables, pattern, candidates:[{style, question}],
facts, gen_model, prompt_version}. Failed records go to <output>.failed.jsonl and are retried on
the next run.

v2: the SQL is parsed with sqlglot (generic dialect) into a numbered FACTS list that the question
must cover. Candidates that omit a WHERE/HAVING literal are dropped; drop counts are printed.

The generator sees only: the serving context (render_context for the record's tables), the
dictionary business definitions for those tables, the SQL, its facts and the style instruction.
It never reads data/eval/ or golden questions. Pii columns are never described.

Resume: each finished record is appended at once; the done-set is the sha1 of its SQL, so a
stopped run continues where it left off.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp
from training.data_gen.gates import gate_reject, snake_leaks
from training.data_gen.profile_args import (
    add_profile_argument,
    load_active_profile,
    pinned_now_text,
)

from t2sql.core.config import REPO_ROOT

ChatFn = Callable[[list[dict[str, str]]], str]  # messages -> reply text

STYLES: tuple[str, ...] = (
    "formal",
    "colloquial",
    "interrogative",
    "concise",
    "typo-abbreviation",
    "multi-clause",
    "output-shape",
    "for-each",
    "which-question",
)
QUESTIONS_PER_SQL = 4
MAX_RETRIES = 2  # so at most 3 model calls per record
TEMPERATURE = 0.7
DEFAULT_MODEL_LABEL = "local-qwen3-4b"
PROGRESS_EVERY = 25
SEED = 0
PROMPT_VERSION = "v3"

STYLE_GUIDE = {
    "formal": "complete sentences, business-report tone, no 'please'",
    "colloquial": "casual everyday wording, like a manager talking to an analyst",
    "interrogative": "a direct question ending with '?'",
    "concise": "very short, telegraphic, under 10 words if possible",
    "typo-abbreviation": "one realistic typo in a word that is NOT a fact (never in a value, "
    "number, column meaning, or comparison); no invented abbreviations",
    "multi-clause": "two or three clauses: the filter or exclusion, then the grouping, then the "
    "ordering or output shape",
    "output-shape": "says the output shape: the columns in a final 'Columns: <alias>, <alias>' "
    "clause, plus rounding and 'in dollars' when the FACTS have them",
    "for-each": "opens with 'For each ...' or 'Per ...' and names the grouping",
    "which-question": "opens with 'Which ...' and asks which entity or value has the top, bottom "
    "or a condition",
}

# Sampling weights for the 4-of-9 draw in styles_for (audit 09 targets, as relative weights).
# The targets (33, 20, 40, 25, 5 x 15 percent) add to 193 percent, so they cannot all be exact
# per-SQL shares; the realised shares are measured and reported, not forced.
STYLE_WEIGHTS: dict[str, float] = {
    "for-each": 0.33,
    "which-question": 0.20,
    "multi-clause": 0.40,
    "output-shape": 0.25,
    "formal": 0.15,
    "colloquial": 0.15,
    "interrogative": 0.15,
    "concise": 0.15,
    "typo-abbreviation": 0.15,
}
# Fixed wording for comparisons (v2 rule 4).
COMPARISON_WORDS: dict[type, str] = {
    exp.EQ: "is",
    exp.NEQ: "is not",
    exp.GT: "is more than",
    exp.GTE: "is at least",
    exp.LT: "is below",
    exp.LTE: "is at most",
}
# Words that add scope unless the SQL or the dictionary says so (v2 rule 2).
BANNED_SCOPE_WORDS = (
    "active, current, currently, recent, most recent, this week, this month, past month, "
    "available, pipeline, open, still, pending, typical"
)
NUMBER_WORDS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen twenty"
).split()
_AGG_WORDS = {exp.Sum: "sum", exp.Avg: "average", exp.Min: "minimum", exp.Max: "maximum"}

_NUMBER = re.compile(r"(?<![A-Za-z_])\d+(?:\.\d+)?")
_TEMPORAL = re.compile(r"^\d{4}-\d{2}-\d{2}")


# ---------- records and resume ----------


def sql_key(sql: str) -> str:
    return hashlib.sha1(sql.encode("utf-8")).hexdigest()


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def done_keys(output: Path) -> set[str]:
    return {sql_key(row["sql"]) for row in load_jsonl(output)}


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        fh.flush()


def styles_for(sql: str, seed: int = SEED) -> list[str]:
    """Weighted draw of 4 distinct styles per SQL (Efraimidis-Spirakis keys), deterministic for a
    given seed and SQL. A style with weight w wins its place with probability rising in w."""
    rng = random.Random(f"{seed}:{sql_key(sql)}")
    keys = {style: rng.random() ** (1.0 / STYLE_WEIGHTS[style]) for style in STYLES}
    return sorted(STYLES, key=lambda style: -keys[style])[:QUESTIONS_PER_SQL]


# ---------- SQL facts (sqlglot, generic dialect) ----------


def _value(node: exp.Expression, hints: Mapping[str, str]) -> str:
    """Plain text for a value: literals keep their exact text, columns get their meaning."""
    if isinstance(node, exp.Literal):
        return f"'{node.this}'" if node.is_string else node.name
    if isinstance(node, exp.Column):
        return _col(node, hints)
    if isinstance(node, (exp.Subquery, exp.Select)):
        return f"the result of a sub-query ({node.sql()})"
    return node.sql()


def _col(node: exp.Expression, hints: Mapping[str, str]) -> str:
    name = node.name if isinstance(node, exp.Column) else node.sql()
    meaning = hints.get(name)
    return f"{name} ({meaning})" if meaning else name


def _conjuncts(node: exp.Expression) -> list[exp.Expression]:
    if isinstance(node, exp.Paren):
        return _conjuncts(node.this)
    if isinstance(node, exp.And):
        return _conjuncts(node.this) + _conjuncts(node.expression)
    return [node]


def _select_text(select: exp.Select, hints: Mapping[str, str]) -> str:
    table = select.args.get("from_") or select.args.get("from")
    where = select.args.get("where")
    target = table.this.name if table is not None and table.this is not None else "another table"
    conds = [_condition(c, hints) for c in _conjuncts(where.this)] if where is not None else []
    return f"in {target}" + (" where " + " and ".join(conds) if conds else "")


def _condition(node: exp.Expression, hints: Mapping[str, str]) -> str:
    """Plain-words description of one WHERE/HAVING conjunct."""
    if isinstance(node, exp.Paren):
        return _condition(node.this, hints)
    if isinstance(node, exp.Not):
        inner = node.this
        if isinstance(inner, exp.Is) and isinstance(inner.expression, exp.Null):
            return f"{_col(inner.this, hints)} has a value (NOT NULL)"
        if isinstance(inner, exp.Exists):
            return f"no matching row exists {_select_text(inner.this, hints)}"
        return f"NOT ({_condition(inner, hints)})"
    if isinstance(node, exp.Exists):
        return f"a matching row exists {_select_text(node.this, hints)}"
    if isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
        return f"{_col(node.this, hints)} is missing (NULL)"
    for cls, words in COMPARISON_WORDS.items():
        if type(node) is cls:
            left, right = node.this, node.expression
            if isinstance(left, exp.Column) and isinstance(right, exp.Column):
                if cls is exp.EQ and left.table != right.table:
                    return f"{_col(left, hints)} matches the related outer row's {right.name}"
                return f"{_col(left, hints)} {words} {_value(right, hints)}"
            return f"{_col(left, hints)} {words} {_value(right, hints)}"
    if isinstance(node, exp.In):
        values = ", ".join(_value(e, hints) for e in node.expressions)
        return f"{_col(node.this, hints)} is one of {values}"
    if isinstance(node, exp.Between):
        low, high = node.args.get("low"), node.args.get("high")
        return (
            f"{_col(node.this, hints)} is between {_value(low, hints)} and "
            f"{_value(high, hints)} (inclusive)"
        )
    if isinstance(node, exp.Or):
        return " OR ".join(_condition(x, hints) for x in _conjuncts_or(node))
    return f"condition: {node.sql()}"


def _conjuncts_or(node: exp.Expression) -> list[exp.Expression]:
    if isinstance(node, exp.Or):
        return _conjuncts_or(node.this) + _conjuncts_or(node.expression)
    return [node]


def _interval_fact(node: exp.Interval, now_text: str) -> str | None:
    """'INTERVAL '30 days'' or 'INTERVAL '30' DAYS' -> one window fact (None if unreadable)."""
    text = node.this.name if isinstance(node.this, exp.Literal) else ""
    unit_node = node.args.get("unit")
    if unit_node is not None:
        text = f"{text} {unit_node.name}"
    match = re.search(r"(\d+)\s*([a-zA-Z]+)", text)
    if not match:
        return None
    amount, unit = match.group(1), match.group(2).lower().rstrip("s")
    return (
        f"Date window: the {amount} {unit}(s) up to {now_text} (the pinned 'now'); "
        "say the window in words, e.g. 'in the last N days'."
    )


def _order_target(node: exp.Expression, select: exp.Select, hints: Mapping[str, str]) -> str:
    """ORDER BY n (ordinal) names the n-th output column, not the number."""
    if isinstance(node, exp.Literal) and not node.is_string and node.name.isdigit():
        position = int(node.name) - 1
        if 0 <= position < len(select.expressions):
            item = select.expressions[position]
            if isinstance(item, exp.Alias):
                return item.alias
            return _col(item, hints) if isinstance(item, exp.Column) else item.sql()
    return _col(node, hints)


def sql_facts(sql: str, hints: Mapping[str, str] | None = None, *, ref_now: datetime) -> list[str]:
    """Deterministic must-cover facts for one SELECT. Raises sqlglot.errors.ParseError.

    `ref_now` is the database's reference "today" (its profile's ref_now).
    """
    hints = hints or {}
    now_text = pinned_now_text(ref_now)
    tree = sqlglot.parse_one(sql)
    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    if select is None:
        return []
    facts: list[str] = []

    if select.args.get("distinct") is not None:
        facts.append("Results are DISTINCT (no duplicates).")

    for item in select.expressions:
        alias = item.alias if isinstance(item, exp.Alias) else ""
        for agg in item.find_all(exp.AggFunc):
            if isinstance(agg, exp.Count):
                arg = agg.this
                if isinstance(arg, exp.Distinct):
                    desc = f"count of DISTINCT {_col(arg.expressions[0], hints)}"
                elif arg is None or isinstance(arg, exp.Star):
                    desc = "count of rows"
                else:
                    desc = f"count of non-NULL {_col(arg, hints)}"
            else:
                name = _AGG_WORDS.get(type(agg), type(agg).__name__.lower())
                desc = f"{name} of {_col(agg.this, hints)}"
            facts.append(f"Aggregate: {desc}" + (f"; output column '{alias}'." if alias else "."))
        if alias and not list(item.find_all(exp.AggFunc)):
            facts.append(f"Output column '{alias}' (plain value, not aggregated).")
        if not isinstance(item, exp.Alias) and not list(item.find_all(exp.AggFunc)):
            if isinstance(item, exp.Column):
                facts.append(f"Output column: {_col(item, hints)}.")

    for div in select.find_all(exp.Div):
        if isinstance(div.expression, exp.Literal) and div.expression.name in ("100", "100.0"):
            facts.append("Unit: the value is divided by 100 (cents converted to dollars).")
            break
    for mul in select.find_all(exp.Mul):
        if isinstance(mul.expression, exp.Literal) and mul.expression.name == "100":
            facts.append("The result is multiplied by 100 (a percentage).")
            break
    for rnd in select.find_all(exp.Round):
        decimals = rnd.args.get("decimals")
        if decimals is not None:
            facts.append(f"Rounded to {decimals.name} decimal places.")

    for case in select.find_all(exp.Case):
        for branch in case.args.get("ifs") or []:
            label = _value(branch.args["true"], hints)
            facts.append(f"Bucket {label} when {_condition(branch.this, hints)}.")
        default = case.args.get("default")
        if default is not None:
            facts.append(f"Otherwise bucket {_value(default, hints)}.")

    for win in select.find_all(exp.Window):
        facts.append(f"Window function: {win.sql()} (a per-row calculation, not a group).")

    for sub in select.find_all(exp.Sub):
        if isinstance(sub.expression, exp.Interval):
            fact = _interval_fact(sub.expression, now_text)
            if fact:
                facts.append(fact)
    if select.find(exp.CurrentTimestamp) is not None or select.find(exp.CurrentDate) is not None:
        facts.append(f"'Now' is the pinned time {now_text}, not the real current time.")
    trunc = select.find(exp.DateTrunc)
    if trunc is not None:
        unit_node = trunc.args.get("unit")
        unit = unit_node.name if unit_node is not None else "period"
        facts.append(f"Calendar {unit} of the pinned date ({now_text}), UTC.")

    where = select.args.get("where")
    if where is not None:
        for cond in _conjuncts(where.this):
            facts.append(f"Filter: {_condition(cond, hints)}.")
    having = select.args.get("having")
    if having is not None:
        for cond in _conjuncts(having.this):
            facts.append(f"Group filter (HAVING): {_condition(cond, hints)}.")

    group = select.args.get("group")
    if group is not None and group.expressions:
        cols = ", ".join(_col(g, hints) for g in group.expressions)
        facts.append(f"Group results by: {cols}.")

    order = select.args.get("order")
    if order is not None and order.expressions:
        parts = []
        for index, key in enumerate(order.expressions):
            direction = "descending" if key.args.get("desc") else "ascending"
            role = "sort by" if index == 0 else "then by (tie-break)"
            target = _order_target(key.this, select, hints)
            parts.append(f"{role} {target} {direction}")
        facts.append("Order: " + "; ".join(parts) + ".")

    limit = select.args.get("limit")
    if limit is not None and limit.expression is not None:
        facts.append(f"Return at most {limit.expression.name} rows (LIMIT).")

    return facts


def _in_projection(lit: exp.Expression, stop: exp.Expression) -> bool:
    """True when the literal sits in a sub-select's output list (e.g. EXISTS (SELECT 1 ...))."""
    child, node = lit, lit.parent
    while node is not None and node is not stop:
        if isinstance(node, exp.Select) and child.arg_key == "expressions":
            return True
        child, node = node, node.parent
    return False


def required_literals(sql: str) -> list[str]:
    """String and number literals inside WHERE/HAVING (incl. sub-queries), temporal excluded."""
    tree = sqlglot.parse_one(sql)
    out: list[str] = []
    for clause in tree.find_all(exp.Where, exp.Having):
        for lit in clause.find_all(exp.Literal):
            if isinstance(lit.parent, (exp.Interval, exp.Cast)) or _in_projection(lit, clause):
                continue
            if _TEMPORAL.match(lit.this):
                continue  # dates are stated as windows in words, not copied
            if lit.this not in out:
                out.append(lit.this)
    return out


def _mentions(question: str, literal: str) -> bool:
    """True when the question contains the literal (case-insensitive, word-bounded).

    Underscores count as spaces ('past_due' -> 'past due'). Integers 0-20 also match their words.
    """
    q = question.lower()
    forms = {literal.lower(), literal.lower().replace("_", " ")}
    if literal.isdigit() and int(literal) < len(NUMBER_WORDS):
        forms.add(NUMBER_WORDS[int(literal)])
    return any(re.search(rf"(?<![\w.]){re.escape(form)}(?![\w])", q) is not None for form in forms)


def missing_literals(question: str, literals: Sequence[str]) -> list[str]:
    return [lit for lit in literals if not _mentions(question, lit)]


# ---------- prompt ----------


def business_definitions(dictionary: Any, tables: Sequence[str], sql: str) -> str:
    """Dictionary text for the given tables: table meanings, non-PII value meanings, metrics."""
    lines: list[str] = []
    for name in tables:
        table = dictionary.tables.get(name)
        if table is None:
            continue
        lines.append(f"- {name}: {table.description}")
        for col_name, col in table.columns.items():
            if col.pii:
                continue
            if col.description:
                lines.append(f"  - {col_name}: {col.description}")
            for value, meaning in col.values.items():
                lines.append(f"  - {col_name} = '{value}' means {meaning}")
    for metric in dictionary.metrics.values():
        if any(re.search(rf"\b{re.escape(t)}\b", metric.sql) for t in tables):
            lines.append(f"- Business metric: {metric.description}")
    for rule in dictionary.global_rules:
        lines.append(f"- Rule: {rule.text}")
    return "\n".join(lines) or "(none)"


def dictionary_hints(dictionary: Any, tables: Sequence[str]) -> dict[str, str]:
    """Column name -> plain meaning (non-PII), for rendering facts in words."""
    hints: dict[str, str] = {}
    for name in tables:
        table = dictionary.tables.get(name)
        if table is None:
            continue
        for col_name, col in table.columns.items():
            if not col.pii and col.description and col_name not in hints:
                hints[col_name] = col.description
    return hints


SYSTEM = (
    "You write natural questions that a business user would ask a company database. "
    "You are given the SQL that answers each question and a numbered list of FACTS about it. "
    "The question must be answered exactly by that SQL's result. Reply with a JSON list only."
)


def build_messages(
    context: str,
    definitions: str,
    sql: str,
    styles: Sequence[str],
    facts: Sequence[str] = (),
) -> list[dict[str, str]]:
    style_lines = "\n".join(f"- {s}: {STYLE_GUIDE[s]}" for s in styles)
    fact_lines = "\n".join(f"{i}. {f}" for i, f in enumerate(facts, start=1)) or "(none)"
    user = (
        f"## Database context\n{context}\n\n"
        f"## Business definitions for these tables\n{definitions}\n\n"
        f"## SQL (its result is the answer)\n{sql}\n\n"
        f"## FACTS (cover every one, in plain words)\n{fact_lines}\n\n"
        f"Write exactly {len(styles)} different questions, one per style below. Rules:\n"
        "- Every FACT must be expressible from the question. Do not add any condition, time "
        "window, ordering, or limit that is not in the FACTS. Do not drop any ordering or limit.\n"
        "- Write like an analyst's request, not a command: most questions have two or three "
        "clauses (the filter or exclusion, the grouping, the ordering or output shape).\n"
        "- If the FACTS have a time window, state its length and its anchor in words, e.g. 'in the "
        "last 90 days up to today' or 'in the 30 days up to and including today'. Never leave a "
        "window implied.\n"
        "- Name every filter, including NULL / missing checks, in plain words. Do not drop one.\n"
        "- Name the counted entity and the aggregate (e.g. 'number of subscriptions', "
        "'average of ... in dollars'). Say 'rate' only if the FACTS divide, and 'percentage' only "
        "if they multiply by 100.\n"
        "- If the SQL rounds, say 'rounded to N decimals' with the N in the SQL; if it divides "
        "cents by 100.0, say 'in dollars'.\n"
        "- Comparisons use fixed words: 'at least' for >=, 'more than' for >, 'at most' for <=, "
        "'below' for <. Name every bucket of a split exactly as the FACTS do.\n"
        f"- Never use these scope words unless a FACT or the definitions use them: "
        f"{BANNED_SCOPE_WORDS}.\n"
        "- Keep every value from the FACTS (names, status words, numbers) in the question. "
        "Write status values in plain words (underscores become spaces).\n"
        "- For the output-shape style, end the question with a clause 'Columns: <alias>, <alias>' "
        "using the SQL's exact AS names, then any sort order. Other styles name output columns "
        "in plain words.\n"
        "- No abbreviations, no glosses, no parentheses, no comments about the question, and no "
        "invented abbreviations such as 'rev'.\n"
        "- Do not use schema table or column names in snake_case; use plain words instead. The "
        "only exception is an output alias inside the final 'Columns:' clause.\n"
        "- Do not mention SQL, queries, joins, or table names.\n"
        "- Use a number only if it appears in the SQL.\n"
        "- Do not open with 'Please', 'Can you' or 'I want'. The for-each style opens with 'For "
        "each' or 'Per', the which-question style with 'Which'. Avoid command openers (List, "
        "Show, Give) unless the style is concise.\n"
        f"Styles:\n{style_lines}\n\n"
        'Reply with a JSON list only, e.g. [{"style": "formal", "question": "..."}].'
    )
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


# ---------- parsing and checks ----------


def parse_candidates(text: str, styles: Sequence[str]) -> list[dict[str, str]] | None:
    """Parse the model's reply into [{style, question}]; None when it does not fit the shape."""
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return None
    if not isinstance(data, list) or len(data) != len(styles):
        return None
    out = []
    for item, style in zip(data, styles, strict=True):
        if not isinstance(item, dict) or not isinstance(item.get("question"), str):
            return None
        question = " ".join(item["question"].split())
        if not question:
            return None
        out.append({"style": style, "question": question})
    return out


def leak_problems(question: str, sql: str, tables: Sequence[str]) -> list[str]:
    """Reasons to reject a question. Empty list means it passes."""
    problems = []
    for word in snake_leaks(question, sql):
        problems.append(f"snake_case leak: {word}")
    for table in tables:
        if "_" in table and re.search(rf"\b{re.escape(table)}\b", question, re.IGNORECASE):
            problems.append(f"table name: {table}")
    mentions_sql = re.search(r"\bsql\b", question, re.IGNORECASE) is not None
    mentions_keyword = re.search(r"\b(SELECT|FROM|JOIN|WHERE)\b", question) is not None
    if mentions_sql or mentions_keyword:
        problems.append("mentions SQL")
    sql_numbers = set(_NUMBER.findall(sql))
    for num in _NUMBER.findall(question):
        if num not in sql_numbers:
            problems.append(f"number not in SQL: {num}")
    return problems


def generate_for_record(
    record: dict[str, Any],
    chat: ChatFn,
    context: str,
    definitions: str,
    seed: int = SEED,
    hints: Mapping[str, str] | None = None,
    drops: Counter[str] | None = None,
    *,
    ref_now: datetime,
) -> tuple[list[dict[str, str]] | None, str]:
    """Up to MAX_RETRIES retries. Returns (candidates or None, last error note).

    Whole-reply problems (leaks, bad shape) trigger a retry. Single candidates that omit a WHERE
    literal are dropped and counted in `drops` under 'missing_literal'; candidates that fail a
    deterministic gate (training/data_gen/gates.py) are counted under the gate reason, e.g.
    'definition:mrr_status_set'. The record passes with the survivors and fails only when none
    survive.
    """
    styles = styles_for(record["sql"], seed)
    facts = sql_facts(record["sql"], hints, ref_now=ref_now)  # raises ParseError if unparseable
    literals = required_literals(record["sql"])
    messages = build_messages(context, definitions, record["sql"], styles, facts)
    error = "no attempt"
    for _ in range(MAX_RETRIES + 1):
        reply = chat(messages)
        cands = parse_candidates(reply, styles)
        if cands is None:
            error = "unparseable reply"
            continue
        problems = [
            f"{c['question']!r}: {p}"
            for c in cands
            for p in leak_problems(c["question"], record["sql"], record.get("tables", []))
        ]
        if problems:
            error = "; ".join(problems[:4])
            continue
        kept = []
        for cand in cands:
            missing = missing_literals(cand["question"], literals)
            if missing:
                if drops is not None:
                    drops["missing_literal"] += 1
                error = f"missing literal {missing}"
                continue
            gate = gate_reject(
                cand["question"], record["sql"], template_question=record.get("question")
            )
            if gate is not None:
                if drops is not None:
                    drops[gate] += 1
                error = f"gate {gate}"
                continue
            kept.append(cand)
        if kept:
            return kept, ""
    return None, error


def template_fields(record: dict[str, Any]) -> dict[str, Any]:
    """The pool fields that split and dedup depend on, copied into every output row."""
    return {
        "template": record.get("template"),
        "pattern": record.get("pattern"),
        "tables": record.get("tables", []),
        "template_question": record.get("question"),
    }


def backfill_template(output: Path, pool: Path) -> int:
    """Add template fields to old rows by joining on sha1(sql). Atomic rewrite.

    Returns the number of rows changed.

    Rows whose SQL is not in the pool, or whose pool record has no template, are left as they are.
    Rows that already carry a template are not touched.
    """
    by_key = {sql_key(r["sql"]): r for r in load_jsonl(pool)}
    rows = load_jsonl(output)
    changed = 0
    for row in rows:
        if row.get("template"):
            continue
        record = by_key.get(sql_key(row["sql"]))
        if record is None or not record.get("template"):
            continue
        row.update(template_fields(record))
        changed += 1
    if changed:
        tmp = output.with_name(output.name + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
        os.replace(tmp, output)
    return changed


def run(
    records: Iterable[dict[str, Any]],
    output: Path,
    chat: ChatFn,
    context_for: Callable[[dict[str, Any]], tuple[str, str]],
    model_label: str,
    seed: int = SEED,
    limit: int = 0,
    log: Callable[[str], None] = print,
    clock: Callable[[], float] = time.perf_counter,
    hints_for: Callable[[dict[str, Any]], Mapping[str, str]] | None = None,
    *,
    ref_now: datetime,
) -> dict[str, int]:
    """Sequential loop with resume. context_for(record) -> (context_text, definitions_text).
    `ref_now` is the database's reference date (its profile's ref_now)."""
    failed_path = output.with_name(output.stem + ".failed.jsonl")
    stale = {str(row.get("prompt_version")) for row in load_jsonl(output)} - {PROMPT_VERSION}
    if stale:
        raise ValueError(
            f"{output} holds rows from prompt {sorted(stale)}; this is {PROMPT_VERSION}. "
            "Use a new --output path so the old and new caches do not mix."
        )
    done = done_keys(output)
    todo = [r for r in records if sql_key(r["sql"]) not in done]
    skipped_degenerate = sum(1 for r in todo if r.get("degenerate"))
    todo = [r for r in todo if not r.get("degenerate")]
    if limit:
        todo = todo[:limit]
    stats: dict[str, int] = {
        "written": 0,
        "failed": 0,
        "skipped_done": len(done),
        "skipped_degenerate": skipped_degenerate,
    }
    drops: Counter[str] = Counter()
    started = clock()
    for index, record in enumerate(todo, start=1):
        context, definitions = context_for(record)
        hints = hints_for(record) if hints_for is not None else {}
        try:
            cands, error = generate_for_record(
                record, chat, context, definitions, seed, hints=hints, drops=drops, ref_now=ref_now
            )
        except sqlglot.errors.ParseError as exc:
            cands, error = None, f"sql parse error: {exc}"
        if cands is None:
            stats["failed"] += 1
            append_jsonl(failed_path, {"sql": record["sql"], "error": error})
        else:
            append_jsonl(
                output,
                {
                    "sql": record["sql"],
                    **template_fields(record),
                    "candidates": cands,
                    "facts": sql_facts(record["sql"], hints, ref_now=ref_now),
                    "gen_model": model_label,
                    "prompt_version": PROMPT_VERSION,
                },
            )
            stats["written"] += 1
        if index % PROGRESS_EVERY == 0 or index == len(todo):
            elapsed = clock() - started
            per = elapsed / index
            eta = per * (len(todo) - index)
            log(
                f"[{index}/{len(todo)}] written={stats['written']} failed={stats['failed']} "
                f"{per:.1f}s/record ETA {eta / 60:.1f} min"
            )
    for kind, count in sorted(drops.items()):
        stats[f"drop_{kind}"] = count
    return stats


# ---------- CLI (needs the database for the schema context) ----------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument(
        "--output", type=Path, default=REPO_ROOT / "data" / "training" / "verbalized.jsonl"
    )
    parser.add_argument("--limit", type=int, default=0, help="process at most N new records")
    parser.add_argument("--model-label", default=DEFAULT_MODEL_LABEL)
    parser.add_argument("--seed", type=int, default=SEED)
    add_profile_argument(parser)
    parser.add_argument(
        "--backfill-template",
        action="store_true",
        help="only: add template fields to existing --output rows from --input (pool); no model",
    )
    args = parser.parse_args(argv)

    if args.backfill_template:
        changed = backfill_template(args.output, args.input)
        print(f"backfilled template fields on {changed} rows in {args.output}", file=sys.stderr)
        return 0

    import psycopg

    from t2sql.core.config import Settings
    from t2sql.dialects import get_dialect
    from t2sql.generation.client import chat as llm_chat
    from t2sql.retrieval.context import render_context
    from t2sql.retrieval.dictionary import load_dictionary

    settings = Settings.from_env()
    active = load_active_profile(args.profile)
    profile = active.profile
    ref_now = active.ref_now
    dictionary = load_dictionary(active.dictionary_path)
    dialect = get_dialect(profile.dialect)
    records = load_jsonl(args.input)

    def model_chat(messages: list[dict[str, str]]) -> str:
        completion = llm_chat(
            settings.llm_base_url,
            messages,
            temperature=TEMPERATURE,
            json_schema=None,
            max_tokens=400,
        )
        return completion.text

    with psycopg.connect(settings.ro_dsn) as conn:
        schema = dialect.introspect(conn, profile.schema_name)

    def context_for(record: dict[str, Any]) -> tuple[str, str]:
        tables = list(record.get("tables", []))
        context = render_context(schema, dictionary, ref_now, tables)
        return context, business_definitions(dictionary, tables, record["sql"])

    def hints_for(record: dict[str, Any]) -> dict[str, str]:
        return dictionary_hints(dictionary, list(record.get("tables", [])))

    stats = run(
        records,
        args.output,
        model_chat,
        context_for,
        args.model_label,
        seed=args.seed,
        limit=args.limit,
        log=lambda line: print(line, file=sys.stderr, flush=True),
        hints_for=hints_for,
        ref_now=ref_now,
    )
    print(f"done: {stats}", file=sys.stderr)
    drops = {k: v for k, v in stats.items() if k.startswith("drop_")}
    print(f"sidecar, dropped candidates by reason: {drops or 'none'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
