"""Retrieved few-shot examples: the k most similar solved questions, with their SQL.

Ranking reuses the table retriever's BM25 and tokenizer (`t2sql.retrieval.bm25`); here each
"document" is one example question. Ties break on (question, sql) so output is deterministic.

Leakage rule: the golden set has only "dev" and "test" sides (`split_of`), and both are used for
scoring, so NO golden item may ever be an example. `ExampleStore` therefore rejects records whose
`template` belongs to a golden split, and `examples_for_eval` additionally drops any example whose
normalised question or SQL equals a golden item, so a copy of an eval item hiding in the training
file cannot leak.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path

from t2sql.retrieval.bm25 import TableDoc, bm25_scores, tokenize
from t2sql.validation.golden import GoldenItem
from t2sql.validation.splits import split_of

_QUESTION_MARK = "## Question\n"
_WS = re.compile(r"\s+")


@dataclass(frozen=True)
class Example:
    question: str
    sql: str
    tables: tuple[str, ...] = ()
    template: str | None = None  # set only when the record came from a templated source


def _norm(text: str) -> str:
    return _WS.sub(" ", text.strip().lower()).rstrip(";").rstrip("?. ")


class ExampleStore:
    def __init__(self, records: Iterable[Example]):
        seen: set[tuple[str, str]] = set()
        kept: list[Example] = []
        for rec in records:
            if rec.template is not None and split_of(rec.template) in ("dev", "test"):
                raise ValueError(f"golden-split template {rec.template!r} cannot be an example")
            key = (rec.question, rec.sql)
            if key in seen:
                continue
            seen.add(key)
            kept.append(rec)
        self._examples = sorted(kept, key=lambda e: (e.question, e.sql))
        self._docs = [
            TableDoc(name=str(i), tokens=tuple(tokenize(e.question)))
            for i, e in enumerate(self._examples)
        ]

    def __len__(self) -> int:
        return len(self._examples)

    @property
    def examples(self) -> tuple[Example, ...]:
        return tuple(self._examples)

    def without(
        self, banned_questions: Collection[str], banned_sql: Collection[str]
    ) -> ExampleStore:
        bq = {_norm(q) for q in banned_questions}
        bs = {_norm(s) for s in banned_sql}
        return ExampleStore(
            e for e in self._examples if _norm(e.question) not in bq and _norm(e.sql) not in bs
        )

    def top_examples(
        self, question: str, k: int = 3, exclude_templates: Collection[str] = ()
    ) -> list[Example]:
        """Up to k most similar examples (score > 0 only), best first."""
        if k <= 0 or not self._examples:
            return []
        scores = bm25_scores(tokenize(question), self._docs)
        banned = set(exclude_templates)
        order = sorted(
            (
                i
                for i, ex in enumerate(self._examples)
                if scores[str(i)] > 0 and (ex.template is None or ex.template not in banned)
            ),
            key=lambda i: (-scores[str(i)], i),  # index order == (question, sql) order
        )
        return [self._examples[i] for i in order[:k]]


def top_examples(
    store: ExampleStore, question: str, k: int = 3, exclude_templates: Collection[str] = ()
) -> list[Example]:
    return store.top_examples(question, k, exclude_templates)


def load_training_jsonl(path: Path) -> list[Example]:
    """Read examples from training chat rows (question after '## Question', SQL in the reply)."""
    out: list[Example] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        msgs = json.loads(line)["messages"]
        user = next(m["content"] for m in msgs if m["role"] == "user")
        reply = json.loads(next(m["content"] for m in reversed(msgs) if m["role"] == "assistant"))
        question = user.rsplit(_QUESTION_MARK, 1)[-1].strip()
        out.append(Example(question=question, sql=reply["sql"]))
    return out


def examples_for_eval(split: str, base: ExampleStore, golden: Iterable[GoldenItem]) -> ExampleStore:
    """Store safe to use while evaluating `split` ("dev", "test", "hard" or "northwind").

    No example equals any golden item (question or SQL), of either split, so the item being
    scored can never retrieve itself or a verbatim copy, and dev tuning never sees test material.
    "hard" and "northwind" are the frozen held-out sets (entry 050); their items come in `golden`.
    """
    if split not in ("dev", "test", "hard", "northwind"):
        raise ValueError(f"split must be dev, test, hard or northwind, got {split!r}")
    items = list(golden)
    return base.without([g.question for g in items], [g.sql for g in items])
