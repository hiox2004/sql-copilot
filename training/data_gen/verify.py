"""Verify and dedupe training candidates; guard against leaking golden (eval) items.

A candidate needs `.question`, `.sql`, `.pattern` (see templates.Candidate). The database call
is injected (`execute`), so tests run with fakes.
"""

from __future__ import annotations

import difflib
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

import sqlglot
from sqlglot import exp

MAX_ROWS = 100
NEAR_DUPLICATE = 0.9

# execute(sql) -> rows; raises on Guard refusal or database error.
Executor = Callable[[str], list]


def sql_shape(sql: str, sqlglot_dialect: str | None = None) -> str:
    """Normalised SQL: lowercase, literals replaced by '?', aliases removed."""
    tree = sqlglot.parse_one(sql, read=sqlglot_dialect)

    def strip(node: exp.Expression) -> exp.Expression | None:
        if isinstance(node, exp.Literal):
            return exp.Placeholder()
        if isinstance(node, exp.Alias):
            return node.this
        if isinstance(node, exp.TableAlias):
            return None
        return node

    return " ".join(tree.transform(strip).sql(dialect=sqlglot_dialect).lower().split())


def _norm_question(text: str) -> str:
    return " ".join(text.lower().split())


@dataclass
class Verifier:
    execute: Executor
    golden_shapes: set[str] = field(default_factory=set)
    golden_questions: list[str] = field(default_factory=list)
    sqlglot_dialect: str | None = None
    rejected: Counter = field(default_factory=Counter)
    _seen: set[str] = field(default_factory=set)

    def _leaks_question(self, question: str) -> bool:
        q = _norm_question(question)
        return any(
            difflib.SequenceMatcher(None, q, g).ratio() > NEAR_DUPLICATE
            for g in self.golden_questions
        )

    def check(self, cand) -> str | None:
        """Return a rejection reason, or None if the candidate is good."""
        try:
            shape = sql_shape(cand.sql, self.sqlglot_dialect)
        except Exception:
            return "unparsable"
        if shape in self.golden_shapes:
            return "golden_shape_leak"
        if self._leaks_question(cand.question):
            return "golden_question_leak"
        if shape in self._seen:
            return "duplicate_shape"
        try:
            first = self.execute(cand.sql)
            second = self.execute(cand.sql)
        except Exception:
            return "guard_or_db_error"
        if not first:
            return "empty_result"
        if len(first) > MAX_ROWS:
            return "too_many_rows"
        if first != second:
            return "not_deterministic"
        self._seen.add(shape)
        return None

    def filter(self, candidates: Iterable) -> list:
        kept = []
        for cand in candidates:
            reason = self.check(cand)
            if reason is None:
                kept.append(cand)
            else:
                self.rejected[reason] += 1
        return kept


def load_golden_references(golden_dir: Path, sqlglot_dialect: str | None) -> tuple[set, list]:
    """Shapes of all golden SQL and normalised golden questions."""
    import yaml

    shapes: set[str] = set()
    questions: list[str] = []
    for path in sorted(golden_dir.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        for item in data.get("items", []):
            shapes.add(sql_shape(item["sql"], sqlglot_dialect))
            questions.append(_norm_question(item["question"]))
    return shapes, questions


def make_db_executor(conn, guard_kwargs: dict) -> Executor:
    """Guard then run read-only, exactly like scripts/check_golden.py."""
    from t2sql.validation.executor import run_guarded
    from t2sql.validation.guard import guard_sql

    def execute(sql: str) -> list:
        guarded = guard_sql(sql, **guard_kwargs)
        return run_guarded(conn, guarded.sql).rows

    return execute
