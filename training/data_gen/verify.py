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
    """Normalised SQL: lowercase, literals -> '?', IN-lists collapsed, aliases resolved.

    Table aliases are replaced by the real table name in column references (so `o.id` and
    `x.id` over `orders` give the same shape) and select-list aliases become `_a`.
    """
    tree = sqlglot.parse_one(sql, read=sqlglot_dialect)
    table_of = {
        t.alias.lower(): t.name.lower() for t in tree.find_all(exp.Table) if t.alias and t.name
    }
    select_aliases = {a.alias.lower() for a in tree.find_all(exp.Alias) if a.alias}

    def strip(node: exp.Expression) -> exp.Expression | None:
        if isinstance(node, exp.Literal):
            return exp.Placeholder()
        if isinstance(node, exp.Alias):
            return node.this
        if isinstance(node, exp.TableAlias):
            return None
        if isinstance(node, exp.Column):
            qualifier = node.table.lower()
            if qualifier:
                node.set("table", exp.to_identifier(table_of.get(qualifier, qualifier)))
            elif node.name.lower() in select_aliases:
                node.set("this", exp.to_identifier("_a"))
        if isinstance(node, exp.In) and node.args.get("expressions"):
            node.set("expressions", [exp.Placeholder()])
        return node

    return " ".join(tree.transform(strip).sql(dialect=sqlglot_dialect).lower().split())


def _norm_question(text: str) -> str:
    return " ".join(text.lower().split())


def _unstable_limit(sql: str, sqlglot_dialect: str | None) -> bool:
    """LIMIT without ORDER BY picks arbitrary rows: two equal runs prove nothing."""
    tree = sqlglot.parse_one(sql, read=sqlglot_dialect)
    return any(
        select.args.get("limit") is not None and select.args.get("order") is None
        for select in tree.find_all(exp.Select)
    )


def literal_values(sql: str, sqlglot_dialect: str | None = None) -> set[tuple[str, str]]:
    """Literal values compared in WHERE/HAVING: ('s', text) for strings, ('n', text) for numbers.

    These are the values a shape hides; coverage-based selection tries to vary them.
    """
    tree = sqlglot.parse_one(sql, read=sqlglot_dialect)
    values: set[tuple[str, str]] = set()
    for clause in [*tree.find_all(exp.Where), *tree.find_all(exp.Having)]:
        for lit in clause.find_all(exp.Literal):
            values.add(("s" if lit.is_string else "n", lit.this))
    return values


@dataclass
class Verifier:
    """Guard + execute + determinism checks, then at most `shape_cap` candidates per shape.

    shape_cap=1 (default) keeps the first passing candidate per shape, as before. With a larger
    cap, filter() executes every candidate of a shape and keeps the ones whose WHERE/HAVING
    literals are least used so far (ties: stable by SQL text). Golden shapes stay blocked
    whatever the cap.
    """

    execute: Executor
    golden_shapes: set[str] = field(default_factory=set)
    golden_questions: list[str] = field(default_factory=list)
    sqlglot_dialect: str | None = None
    shape_cap: int = 1
    rejected: Counter = field(default_factory=Counter)
    _seen: set[str] = field(default_factory=set)
    _kept_per_shape: Counter = field(default_factory=Counter)
    _literals_per_shape: dict = field(default_factory=dict)
    kept_string_literals: set = field(default_factory=set)
    progress: Callable[[int], None] | None = None  # called with the run count every 100 runs
    _runs: int = 0

    def __post_init__(self) -> None:
        if self.shape_cap < 1:
            raise ValueError("shape_cap must be >= 1")

    @property
    def distinct_string_literals(self) -> int:
        """Number of distinct string literal values across all kept candidates."""
        return len(self.kept_string_literals)

    def _leaks_question(self, question: str) -> bool:
        q = _norm_question(question)
        return any(
            difflib.SequenceMatcher(None, q, g).ratio() > NEAR_DUPLICATE
            for g in self.golden_questions
        )

    def _screen(self, cand) -> tuple[str | None, str | None]:
        """Cheap checks that need no execution: (reason, shape)."""
        try:
            shape = sql_shape(cand.sql, self.sqlglot_dialect)
        except Exception:
            return "unparsable", None
        if shape in self.golden_shapes:
            return "golden_shape_leak", shape
        if self._leaks_question(cand.question):
            return "golden_question_leak", shape
        return None, shape

    def _run(self, cand) -> str | None:
        """Execute twice and check result size, emptiness and determinism."""
        self._runs += 1
        if self.progress is not None and self._runs % 100 == 0:
            self.progress(self._runs)
        try:
            first = self.execute(cand.sql)
            second = self.execute(cand.sql)
        except Exception:
            return "guard_or_db_error"
        if not first or all(v is None for row in first for v in row):
            return "empty_result"
        # One row of zeros/NULLs: the anti-join or count over an empty complement (always 0).
        if len(first) == 1 and all(v is None or v == 0 for v in first[0]):
            return "degenerate_zero"
        if len(first) > MAX_ROWS:
            return "too_many_rows"
        if _unstable_limit(cand.sql, self.sqlglot_dialect):
            return "not_deterministic"
        if Counter(map(repr, first)) != Counter(map(repr, second)):
            return "not_deterministic"
        return None

    def _keep(self, cand, shape: str) -> None:
        literals = literal_values(cand.sql, self.sqlglot_dialect)
        self._seen.add(shape)
        self._kept_per_shape[shape] += 1
        self._literals_per_shape.setdefault(shape, set()).update(literals)
        self.kept_string_literals.update(v for kind, v in literals if kind == "s")

    def _overflow_reason(self) -> str:
        # cap=1 keeps the historical reason so default stats are unchanged.
        return "duplicate_shape" if self.shape_cap == 1 else "shape_cap"

    def check(self, cand) -> str | None:
        """Return a rejection reason, or None if the candidate is good (streaming, one at a time).

        filter() is the coverage-aware path for shape_cap > 1; check() keeps the first passing
        candidates per shape in arrival order.
        """
        reason, shape = self._screen(cand)
        if reason is not None:
            return reason
        if self._kept_per_shape[shape] >= self.shape_cap:
            return self._overflow_reason()
        reason = self._run(cand)
        if reason is not None:
            return reason
        self._keep(cand, shape)
        return None

    def filter(self, candidates: Iterable) -> list:
        if self.shape_cap == 1:
            kept = []
            for cand in candidates:
                reason = self.check(cand)
                if reason is None:
                    kept.append(cand)
                else:
                    self.rejected[reason] += 1
            return kept
        return self._filter_by_coverage(list(candidates))

    def _filter_by_coverage(self, candidates: list) -> list:
        pending: dict[str, list[tuple[int, object]]] = {}
        seen_sql: set[str] = set()
        for idx, cand in enumerate(candidates):
            sql_key = " ".join(cand.sql.split())
            if sql_key in seen_sql:  # identical SQL from another template path: no new information
                self.rejected["duplicate_sql"] += 1
                continue
            seen_sql.add(sql_key)
            reason, shape = self._screen(cand)
            if reason is not None:
                self.rejected[reason] += 1
            else:
                pending.setdefault(shape, []).append((idx, cand))
        chosen: list[tuple[int, object]] = []
        for shape, items in pending.items():
            room = self.shape_cap - self._kept_per_shape[shape]
            if room <= 0:
                self.rejected["shape_cap"] += len(items)
                continue
            valid = []
            for idx, cand in items:
                reason = self._run(cand)
                if reason is None:
                    valid.append((idx, cand, literal_values(cand.sql, self.sqlglot_dialect)))
                else:
                    self.rejected[reason] += 1
            picks = self._pick_by_coverage(shape, valid, room)
            picked = {idx for idx, _, _ in picks}
            self.rejected["shape_cap"] += sum(1 for idx, _, _ in valid if idx not in picked)
            for idx, cand, _ in picks:
                self._keep(cand, shape)
                chosen.append((idx, cand))
        chosen.sort(key=lambda pair: pair[0])
        return [cand for _, cand in chosen]

    def _pick_by_coverage(self, shape: str, valid: list, room: int) -> list:
        """Greedy: fewest literal values already used by kept candidates, then SQL text."""
        used = set(self._literals_per_shape.get(shape, set()))
        remaining = sorted(valid, key=lambda item: item[1].sql)
        picks = []
        while remaining and len(picks) < room:
            best = min(remaining, key=lambda item: len(item[2] & used))
            remaining.remove(best)
            picks.append(best)
            used |= best[2]
        return picks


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
