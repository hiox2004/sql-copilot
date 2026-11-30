"""Production few-shot examples: load the store once, pick the best K per question.

The eval runner (scripts/run_rag_eval.py) builds its store with a leak filter so golden items
cannot retrieve their own twins. Production uses the FULL store instead, with two rules only:

- an example whose question equals a golden question is dropped (the golden set must never be
  shown to the model, even when the file holds a copy); SQL near-duplicates are kept, and
- an example whose question or SQL names a PII column (dictionary `pii: true`) is dropped, so
  the model never sees a personal-data column name that the context hides.

Failure never stops the service: a missing or empty store, or unreadable golden items, means
"serve with no examples" plus a log warning. Missing golden items disable examples entirely,
because the leak rule cannot then be enforced.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Sequence
from pathlib import Path

from t2sql.retrieval.examples import Example, ExampleStore, load_training_jsonl
from t2sql.retrieval.examples_v2 import select_examples
from t2sql.validation.golden import load_all_golden

log = logging.getLogger("t2sql.examples")
_WORD = re.compile(r"[a-z0-9_]+")


class ExampleService:
    """Holds the safe store in memory and answers `select(question, tables)`."""

    def __init__(self, examples: Sequence[Example], selector: str, k: int) -> None:
        self.selector = selector
        self.k = k
        self._rows = [
            {"question": e.question, "sql": e.sql, "tables": list(e.tables), "template": e.template}
            for e in examples
        ]
        self._by_key = {(e.question, e.sql): e for e in examples}

    @property
    def enabled(self) -> bool:
        return self.k > 0 and bool(self._rows)

    def __len__(self) -> int:
        return len(self._rows)

    def select(self, question: str, tables: Sequence[str]) -> list[Example]:
        """Up to k examples for this question, best first. `tables` are the retrieved tables."""
        if not self.enabled:
            return []
        picked = select_examples(self.selector, self._rows, question, sorted(tables), self.k)
        return [self._by_key[(row["question"], row["sql"])] for row in picked[: self.k]]


def _disabled(selector: str, k: int) -> ExampleService:
    return ExampleService([], selector, k)


def _names_pii(example: Example, pii_names: Collection[str]) -> bool:
    words = set(_WORD.findall(f"{example.question} {example.sql}".lower()))
    return bool(words & set(pii_names))


def _load_stores(paths: Sequence[Path]) -> list[Example]:
    """Concatenate the rows of every readable store. A bad store is skipped, never fatal."""
    rows: list[Example] = []
    for path in paths:
        try:
            rows.extend(load_training_jsonl(path))
        except FileNotFoundError:
            log.warning("example store not found at %s; skipping it", path)
        except Exception as exc:  # noqa: BLE001  # a corrupt file must not stop the API
            log.warning(
                "example store %s unreadable (%s); skipping it", path, exc.__class__.__name__
            )
    return rows


def load_example_service(
    *,
    paths: Sequence[Path],
    k: int,
    selector: str,
    golden_dir: Path,
    pii_names: Collection[str],
) -> ExampleService:
    """Build the production service from one or more stores, loaded in order and concatenated.

    A missing or unreadable store is skipped with a warning; the others still count.
    Never raises for a bad store or golden directory."""
    if k <= 0:
        log.info("few-shot examples disabled (EXAMPLES_K=0)")
        return _disabled(selector, k)
    try:
        golden_questions = [g.question for g in load_all_golden(golden_dir)]
    except Exception as exc:  # noqa: BLE001  # any read/parse problem: fail closed
        log.warning("golden set unreadable (%s); serving with no examples", exc.__class__.__name__)
        return _disabled(selector, k)
    if not golden_questions:  # a missing directory is an empty list, not an error: fail closed
        log.warning("no golden items found in %s; serving with no examples", golden_dir)
        return _disabled(selector, k)
    loaded = _load_stores(paths)

    store = ExampleStore(loaded).without(golden_questions, [])
    safe = [e for e in store.examples if not _names_pii(e, pii_names)]
    log.info(
        "example store: %d rows, %d after golden and PII filters",
        len(loaded),
        len(safe),
    )
    if not safe:
        log.warning("no usable example rows in any store; serving with no examples")
        return _disabled(selector, k)
    return ExampleService(safe, selector, k)
