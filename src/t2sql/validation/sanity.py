"""Result-sanity checks: cheap, pure-Python signals that a query ran but its answer looks wrong.

These run on the rows a query returned, plus the question text. They never decide correctness;
they only flag results a human (or a later repair step) should look at. Thresholds are module
constants so they can be read and changed in one place. None of them is tuned on the dev split
yet; `scripts/audit/eval_signal_sanity.py` measures how well they separate right from wrong.

Pure Python: no dialect names, no database access, no FastAPI.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

# Same value as validation.guard.DEFAULT_MAX_ROWS: a result this long was probably cut by LIMIT.
ROW_CAP = 1000

# A single numeric answer above this is suspicious for almost any business question here.
HUGE_SCALAR = 1e9
# A cents-looking column whose largest value is above this, asked about in dollars, is suspicious.
CENTS_COLUMN_MAX = 1e8

# Duplicate rows: at least this many surplus copies AND at least this share of all rows.
DUPLICATE_MIN_EXTRA = 5
DUPLICATE_MIN_FRACTION = 0.2

AMOUNT_WORDS = ("revenue", "amount", "mrr", "total", "price", "cents")
DOLLAR_WORDS = frozenset({"dollar", "dollars", "usd"})
PER_ROW_WORDS = frozenset({"each", "every"})


@dataclass(frozen=True)
class Flag:
    code: str
    message: str


def _is_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float, Decimal)):
        return not (isinstance(value, float) and math.isnan(value))
    return False


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", text.lower()))


def _mentions_dollars(question: str) -> bool:
    return "$" in question or bool(_words(question) & DOLLAR_WORDS)


def _asks_per_row(question: str) -> bool:
    return bool(_words(question) & PER_ROW_WORDS)


def _is_single_cell(rows: Sequence[Sequence[Any]]) -> bool:
    return len(rows) == 1 and len(rows[0]) == 1


def _check_empty(rows: Sequence[Sequence[Any]]) -> list[Flag]:
    if len(rows) == 0:
        return [Flag("empty_result", "query returned 0 rows")]
    return []


def _check_all_null(rows: Sequence[Sequence[Any]]) -> list[Flag]:
    cells = [cell for row in rows for cell in row]
    if cells and all(cell is None for cell in cells):
        return [Flag("all_null", "every cell in the result is NULL")]
    return []


def _check_row_cap(rows: Sequence[Sequence[Any]]) -> list[Flag]:
    if len(rows) >= ROW_CAP:
        return [
            Flag(
                "hit_row_cap",
                f"{len(rows)} rows, at or above the {ROW_CAP}-row cap; answer may be cut off",
            )
        ]
    return []


def _check_single_cell_zero(rows: Sequence[Sequence[Any]]) -> list[Flag]:
    if _is_single_cell(rows) and _is_number(rows[0][0]) and rows[0][0] == 0:
        return [Flag("single_cell_zero", "the whole answer is a single zero")]
    return []


def _check_negative_amount(columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[Flag]:
    flags: list[Flag] = []
    for index, name in enumerate(columns):
        lowered = name.lower()
        if not any(word in lowered for word in AMOUNT_WORDS):
            continue
        negatives = [
            row[index]
            for row in rows
            if index < len(row) and _is_number(row[index]) and row[index] < 0
        ]
        if negatives:
            flags.append(
                Flag(
                    "negative_amount",
                    f"column '{name}' has {len(negatives)} negative value(s), e.g. {negatives[0]}",
                )
            )
    return flags


def _check_huge_scale(
    question: str, columns: Sequence[str], rows: Sequence[Sequence[Any]]
) -> list[Flag]:
    if _is_single_cell(rows) and _is_number(rows[0][0]) and abs(rows[0][0]) > HUGE_SCALAR:
        return [Flag("huge_scale", f"single number {rows[0][0]} is above {HUGE_SCALAR:g}")]
    if not _mentions_dollars(question):
        return []
    flags: list[Flag] = []
    for index, name in enumerate(columns):
        lowered = name.lower()
        if not (lowered.endswith("_cents") or "amount" in lowered):
            continue
        values = [row[index] for row in rows if index < len(row) and _is_number(row[index])]
        if values and max(values) > CENTS_COLUMN_MAX:
            flags.append(
                Flag(
                    "huge_scale",
                    f"possible cents vs dollars: column '{name}' peaks at {max(values)}, "
                    "but the question asks in dollars",
                )
            )
    return flags


def _check_duplicate_rows(question: str, rows: Sequence[Sequence[Any]]) -> list[Flag]:
    if _asks_per_row(question) or not rows:
        return []
    seen: set[str] = set()
    duplicates = 0
    for row in rows:
        key = repr(tuple(row))
        if key in seen:
            duplicates += 1
        else:
            seen.add(key)
    if duplicates >= DUPLICATE_MIN_EXTRA and duplicates / len(rows) >= DUPLICATE_MIN_FRACTION:
        return [
            Flag(
                "duplicate_rows",
                f"{duplicates} of {len(rows)} rows are exact copies of an earlier row",
            )
        ]
    return []


def check_result(question: str, columns: list[str], rows: list[tuple | list]) -> list[Flag]:
    """Return every sanity flag that fires for one result (empty list: nothing suspicious)."""
    flags: list[Flag] = []
    flags += _check_empty(rows)
    flags += _check_all_null(rows)
    flags += _check_row_cap(rows)
    flags += _check_single_cell_zero(rows)
    flags += _check_negative_amount(columns, rows)
    flags += _check_huge_scale(question, columns, rows)
    flags += _check_duplicate_rows(question, rows)
    return flags
