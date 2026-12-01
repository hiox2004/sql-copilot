"""Paired statistics for comparing two eval runs that answered the same items.

Pure stdlib (no numpy/scipy). Inputs are per-item correctness flags, aligned by position.

Definitions used everywhere:
- b = items A got right and B got wrong ("A-only")
- c = items A got wrong and B got right ("B-only")
- net gain of B over A = c - b
- accuracy difference = accuracy(B) - accuracy(A), resampled with the items kept paired
"""

from __future__ import annotations

import math
import random
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import comb

BOOTSTRAP_RESAMPLES = 10_000
BOOTSTRAP_SEED = 20261107
ALPHA = 0.05

FAILURE_CLASSES = (
    "correct",
    "refused",
    "json_failure",
    "guard_reject",
    "invented_column",
    "invented_table",
    "other_error",
    "wrong_rows",
    "unknown",
)
# A refusal (prompt v4) answers nothing: it is never correct for accuracy, but it is reported
# on its own so "said no" is not mixed up with "wrong SQL" or with unknown records.
REFUSED_CLASS = "refused"
# Postgres messages: 'column "x" does not exist', 'undefined column'.
_COLUMN_MISSING = re.compile(r"\bcolumn\b[^\n]*\bdoes not exist|undefined column", re.IGNORECASE)
# Postgres message: 'relation "x" does not exist'.
_TABLE_MISSING = re.compile(r'relation "[^"]*" does not exist', re.IGNORECASE)


@dataclass(frozen=True)
class PairedResult:
    n: int
    acc_a: float
    acc_b: float
    b: int  # A right, B wrong
    c: int  # A wrong, B right
    p_value: float
    ci_low: float  # 95% CI of accuracy(B) - accuracy(A)
    ci_high: float

    @property
    def net_gain(self) -> int:
        return self.c - self.b

    @property
    def verdict(self) -> str:
        """'noise' unless p < 0.05 AND the bootstrap CI excludes 0."""
        if self.p_value < ALPHA and (self.ci_low > 0 or self.ci_high < 0):
            return "B better" if self.ci_low > 0 else "A better"
        return "noise"


def mcnemar_exact_p(b: int, c: int) -> float:
    """Two-sided exact McNemar test: binomial(n=b+c, p=0.5) on the discordant pairs."""
    if b < 0 or c < 0:
        raise ValueError("discordant counts must be >= 0")
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    lower_tail = sum(comb(n, i) for i in range(k + 1)) / 2**n
    return min(1.0, 2.0 * lower_tail)


def paired_bootstrap_ci(
    a: Sequence[bool],
    b: Sequence[bool],
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
    alpha: float = ALPHA,
) -> tuple[float, float]:
    """Percentile CI of accuracy(B) - accuracy(A); items resampled with replacement as pairs.

    Deterministic: the same inputs and seed always give the same interval.
    """
    if len(a) != len(b):
        raise ValueError("a and b must cover the same items")
    n = len(a)
    if n == 0:
        raise ValueError("no items")
    # Per-item difference B - A in {-1, 0, 1}; resampling this list is resampling the pairs.
    diffs = [int(y) - int(x) for x, y in zip(a, b, strict=True)]
    rng = random.Random(seed)
    means = sorted(sum(rng.choices(diffs, k=n)) / n for _ in range(resamples))
    lo_idx = int((alpha / 2) * resamples)
    hi_idx = min(resamples - 1, int(round((1 - alpha / 2) * resamples)) - 1)
    return means[lo_idx], means[hi_idx]


def paired_compare(a: Sequence[bool], b: Sequence[bool]) -> PairedResult:
    """Compare run A with run B on the same items (position i is the same item in both)."""
    if len(a) != len(b):
        raise ValueError("a and b must cover the same items")
    if not a:
        raise ValueError("no items")
    a_flags = [bool(x) for x in a]
    b_flags = [bool(y) for y in b]
    n = len(a_flags)
    only_a = sum(1 for x, y in zip(a_flags, b_flags, strict=True) if x and not y)
    only_b = sum(1 for x, y in zip(a_flags, b_flags, strict=True) if y and not x)
    ci_low, ci_high = paired_bootstrap_ci(a_flags, b_flags)
    return PairedResult(
        n=n,
        acc_a=sum(a_flags) / n,
        acc_b=sum(b_flags) / n,
        b=only_a,
        c=only_b,
        p_value=mcnemar_exact_p(only_a, only_b),
        ci_low=ci_low,
        ci_high=ci_high,
    )


def _error_text(record: Mapping) -> str:
    # error_text is the final error; first_error is the model's first rejection (fallback).
    for key in ("error_text", "error", "first_error"):
        value = record.get(key)
        if value:
            return str(value)
    return ""


def failure_class(record: Mapping) -> str:
    """Classify one result item by where it ended. Missing keys give 'unknown', never a crash.

    Uses the item fields 'match', 'stage' (json|guard|exec|match|wrong_rows) and the error
    text ('error_text', then 'error', then 'first_error') for exec failures.
    """
    if record.get("match") or record.get("stage") == "match":
        return "correct"
    if record.get("refused") or record.get("stage") == "refused":
        return REFUSED_CLASS
    stage = record.get("stage")
    # New result files mark verify rejections as stage 'verify'. Older files left them at 'json'
    # with json_ok true (valid JSON, but the Guard/EXPLAIN rejected the SQL): classify by error.
    if stage == "verify" or (stage == "json" and record.get("json_ok")):
        text = _error_text(record)
        if _COLUMN_MISSING.search(text):
            return "invented_column"
        if _TABLE_MISSING.search(text):
            return "invented_table"
        return "guard_reject"
    if stage == "json":
        return "json_failure"
    if stage == "guard":
        return "guard_reject"
    if stage == "wrong_rows":
        return "wrong_rows"
    if stage == "exec":
        text = _error_text(record)
        if _COLUMN_MISSING.search(text):
            return "invented_column"
        if _TABLE_MISSING.search(text):
            return "invented_table"
        return "other_error"
    return "unknown"


def is_correct(record: Mapping) -> bool:
    """Accuracy flag for one item: only 'correct' counts. Refusals and failures are not correct."""
    return failure_class(record) == "correct"


def flip_counts(classes_a: Sequence[str], classes_b: Sequence[str]) -> Counter:
    """Count items that moved from class X in A to class Y in B (X != Y only)."""
    if len(classes_a) != len(classes_b):
        raise ValueError("class lists must cover the same items")
    return Counter((x, y) for x, y in zip(classes_a, classes_b, strict=True) if x != y)


def percentile(values: Sequence[float], q: float) -> float:
    """Nearest-rank percentile, q in [0, 1]."""
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))
    return ordered[idx]
