"""Few-shot example selectors (v2): pick the K stored examples to show the model.

`select_examples(name, store, question, tables, k)` is the single entry point. Each store record is
a dict with keys question, sql, tables, pattern, template (and optional source). Every selector is
deterministic and uses only the standard library plus sqlglot (already a project dependency).

Selectors
- lexical: BM25 over example questions, the same ranking as `ExampleStore.top_examples` (baseline).
- tables:  examples whose tables overlap the retrieved tables most, then lexical.
- mmr:     lexical relevance with maximal-marginal-relevance diversity, so the K examples differ.
- shape:   prefer examples whose SQL shape (group, top-N, ratio, anti-join, joins) matches the
           shape the question seems to ask for.
- hybrid:  MMR over a weighted mix of table overlap and lexical relevance.

Nothing here decides leakage: callers must remove golden items (see `examples.examples_for_eval`)
before passing a store in. This module only ranks.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from t2sql.retrieval.bm25 import TableDoc, bm25_scores, tokenize

SELECTORS = ("lexical", "tables", "mmr", "shape", "hybrid")
MMR_LAMBDA = 0.7  # weight on relevance versus diversity
SHAPE_EXTRA_PENALTY = 0.5  # per shape feature the example has but the question did not ask for
HYBRID_TABLE_WEIGHT = 0.5

_QUESTION_MARK = "## Question\n"
_GROUP_RE = re.compile(r"\b(per|each|every|by|breakdown|grouped|split)\b")
_TOPN_RE = re.compile(
    r"\b(top|highest|lowest|largest|biggest|smallest|fewest|most|least|best|worst)\b"
)
_RATIO_RE = re.compile(r"\b(ratio|percent|percentage|share|rate|proportion)\b|%")
_ANTI_RE = re.compile(r"\b(never|without|no|none|zero|missing|not|haven't|hasn't|didn't|doesn't)\b")
_FEATURES = ("group", "topn", "ratio", "anti", "join")


@dataclass(frozen=True)
class SqlShape:
    joins: int
    group: bool
    topn: bool
    ratio: bool
    anti: bool
    skeleton: str | None  # literals replaced by "?"; None when the SQL does not parse

    def features(self) -> set[str]:
        present = {"group": self.group, "topn": self.topn, "ratio": self.ratio, "anti": self.anti}
        out = {name for name, on in present.items() if on}
        if self.joins > 0:
            out.add("join")
        return out


@cache
def sql_shape(sql: str) -> SqlShape:
    """Structural facts about one query. Uses sqlglot's default reader (no dialect name needed)."""
    try:
        tree = sqlglot.parse_one(sql)
    except SqlglotError:
        return SqlShape(0, False, False, False, False, None)
    anti = any(isinstance(n.this, (exp.Exists, exp.In)) for n in tree.find_all(exp.Not))
    left = any(str(j.args.get("side") or "").upper() == "LEFT" for j in tree.find_all(exp.Join))
    if left:
        anti = anti or any(
            isinstance(n, exp.Is)
            and isinstance(n.expression, exp.Null)
            and not isinstance(n.parent, exp.Not)
            for n in tree.find_all(exp.Is)
        )
    skeleton_tree = tree.transform(
        lambda node: exp.Placeholder() if isinstance(node, exp.Literal | exp.Boolean) else node
    )
    return SqlShape(
        joins=len(list(tree.find_all(exp.Join))),
        group=tree.find(exp.Group) is not None,
        topn=tree.find(exp.Limit) is not None,
        ratio=bool(list(tree.find_all(exp.Div))),
        anti=anti,
        skeleton=skeleton_tree.sql().lower(),
    )


def normalise_sql(sql: str) -> str:
    """Lowercase, single spaces, no trailing semicolon. Used for twin checks."""
    return " ".join(sql.lower().split()).rstrip(";").strip()


@cache
def _question_tokens(question: str) -> tuple[str, ...]:
    return tuple(tokenize(question))


def _question_features(question: str, n_tables: int) -> set[str]:
    text = question.lower()
    wanted: set[str] = set()
    if _GROUP_RE.search(text):
        wanted.add("group")
    if _TOPN_RE.search(text):
        wanted.add("topn")
    if _RATIO_RE.search(text):
        wanted.add("ratio")
    if _ANTI_RE.search(text):
        wanted.add("anti")
    if n_tables >= 2:
        wanted.add("join")
    return wanted


def _dedupe_sorted(store: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Unique (question, sql) pairs sorted the way ExampleStore sorts them (tie-break order)."""
    seen: set[tuple[str, str]] = set()
    kept: list[dict[str, Any]] = []
    for rec in store:
        key = (rec["question"], rec["sql"])
        if key not in seen:
            seen.add(key)
            kept.append(rec)
    return sorted(kept, key=lambda r: (r["question"], r["sql"]))


def _lexical_raw(question: str, recs: list[dict[str, Any]]) -> list[float]:
    docs = [
        TableDoc(name=str(i), tokens=_question_tokens(r["question"])) for i, r in enumerate(recs)
    ]
    scores = bm25_scores(tokenize(question), docs)
    return [scores[str(i)] for i in range(len(recs))]


def _mmr(candidates: list[int], rel: list[float], sim: Any, k: int) -> list[int]:
    chosen: list[int] = []
    pool = list(candidates)
    while pool and len(chosen) < k:
        best = max(
            pool,
            key=lambda i: (
                MMR_LAMBDA * rel[i]
                - (1 - MMR_LAMBDA) * max((sim(i, j) for j in chosen), default=0.0),
                -i,
            ),
        )
        chosen.append(best)
        pool.remove(best)
    return chosen


def select_examples(
    name: str,
    store: list[dict],
    question: str,
    tables: Sequence[str],
    k: int,
) -> list[dict]:
    """Up to k store records for `question`, best first. Deterministic. Empty when nothing fits."""
    if name not in SELECTORS:
        raise ValueError(f"unknown selector {name!r}; choose from {SELECTORS}")
    if k <= 0 or not store:
        return []
    recs = _dedupe_sorted(store)
    raw = _lexical_raw(question, recs)
    top = max(raw) if raw else 0.0
    lex = [s / top if top > 0 else 0.0 for s in raw]  # 0..1, 0 means no shared word
    want = {t.lower() for t in tables}
    rec_tables = [{t.lower() for t in (r.get("tables") or ())} for r in recs]
    shared = [len(want & rt) for rt in rec_tables]
    frac = [s / len(want) if want else 0.0 for s in shared]
    indices = range(len(recs))

    if name == "lexical":
        cand = [i for i in indices if raw[i] > 0]
        return [recs[i] for i in sorted(cand, key=lambda i: (-raw[i], i))[:k]]

    if name == "tables":
        cand = [i for i in indices if shared[i] > 0 or raw[i] > 0]
        order = sorted(cand, key=lambda i: (-shared[i], -lex[i], i))
        return [recs[i] for i in order[:k]]

    shapes = [sql_shape(r["sql"]) for r in recs]
    tok_sets = [
        frozenset(re.findall(r"\w+", s.skeleton)) if s.skeleton else frozenset() for s in shapes
    ]
    patterns = [r.get("pattern") or "" for r in recs]

    def sim(i: int, j: int) -> float:
        same = 0.5 if patterns[i] and patterns[i] == patterns[j] else 0.0
        union = tok_sets[i] | tok_sets[j]
        jac = len(tok_sets[i] & tok_sets[j]) / len(union) if union else 0.0
        return same + 0.5 * jac

    if name == "mmr":
        cand = [i for i in indices if raw[i] > 0]
        return [recs[i] for i in _mmr(cand, lex, sim, k)]

    if name == "hybrid":
        cand = [i for i in indices if raw[i] > 0 or shared[i] > 0]
        rel = [HYBRID_TABLE_WEIGHT * frac[i] + (1 - HYBRID_TABLE_WEIGHT) * lex[i] for i in indices]
        return [recs[i] for i in _mmr(cand, rel, sim, k)]

    # shape
    asked = _question_features(question, len(want))
    scores: dict[int, float] = {}
    for i in indices:
        has = shapes[i].features()
        match = len(asked & has)
        if raw[i] > 0 or match > 0:
            scores[i] = match - SHAPE_EXTRA_PENALTY * len(has - asked)
    order = sorted(scores, key=lambda i: (-scores[i], -lex[i], i))
    return [recs[i] for i in order[:k]]


def load_store(path: Path) -> list[dict]:
    """Read a store file: flat JSONL rows (sql, tables, pattern, template, question) or chat rows
    from training (question after '## Question', SQL in the assistant reply, meta for the rest)."""
    out: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if "messages" in row:
            msgs = row["messages"]
            user = next(m["content"] for m in msgs if m["role"] == "user")
            reply = json.loads(
                next(m["content"] for m in reversed(msgs) if m["role"] == "assistant")
            )
            meta = row.get("meta") or {}
            out.append(
                {
                    "question": user.rsplit(_QUESTION_MARK, 1)[-1].strip(),
                    "sql": reply["sql"],
                    "tables": list(meta.get("tables") or []),
                    "pattern": meta.get("pattern", ""),
                    "template": meta.get("template"),
                    "source": path.name,
                }
            )
        else:
            for key in ("question", "sql"):
                if key not in row:
                    raise ValueError(f"{path}: row is missing {key!r}")
            out.append(
                {
                    "question": row["question"],
                    "sql": row["sql"],
                    "tables": list(row.get("tables") or []),
                    "pattern": row.get("pattern", ""),
                    "template": row.get("template"),
                    "source": path.name,
                }
            )
    return out
