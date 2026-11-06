"""Map a question onto ONE dictionary metric, or say that none fits (precision first).

A metric answer is a fixed SQL template, so it is only safe when the question asks for exactly
what that template computes. A false positive (wrong metric, or a breakdown the template cannot
show) is worse than a miss, because the user gets a confident wrong number. So the rules are strict:

1. Score the question against each metric's name, synonyms and description with the same BM25
   code the table retrieval uses (`bm25_scores`, `tokenize`).
2. Accept only when the best score clears MIN_SCORE and beats the runner-up by MARGIN of itself.
   A tie or near-tie is ambiguous and returns None.
3. Reject breakdown words ("by plan", "per month", "top", "compare", ...): a single metric value
   cannot answer them.
4. Reject time phrases the metric does not implement ("last 30 days" on a metric with no window).
5. Bind a window only when the question states one ("last 14 days"); otherwise the dictionary
   default is used.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from t2sql.core.dictionary_models import Dictionary, Metric
from t2sql.core.metric_render import render_metric_sql
from t2sql.retrieval.bm25 import TableDoc, bm25_scores, tokenize

MIN_SCORE = 1.0  # best BM25 score needed before we even consider a match
MARGIN = 0.3  # best must exceed the runner-up by this fraction of itself

# Words a single metric value cannot answer. Matched on the raw question, case-insensitively.
_BREAKDOWN = re.compile(
    r"\b(by|per|each|every|top|compare|comparison|versus|vs|breakdown|break down|split|trend|"
    r"over time|grouped|group|rank|ranking|best|worst|highest|lowest|for each|weekly|daily|"
    r"quarterly|yearly|month over month|year over year)\b",
    re.IGNORECASE,
)

# Words that add a filter, a share or an aggregate the plain metric SQL does not compute.
_EXTRA_CONSTRAINT = re.compile(
    r"\b(which|who|whose|where|that|with|without|not|never|but|percent|percentage|share|"
    r"average|avg|median|mean|distinct|unique|at least|more than|less than|per cent)\b|%",
    re.IGNORECASE,
)

# Any time phrase at all. If present, the matched metric must implement one of its time scopes.
_TIME_WORDS = re.compile(
    r"\b(last|past|previous|this|since|during|yesterday|today|ytd|year|quarter|week|month|"
    r"days?|within|recent|recently)\b",
    re.IGNORECASE,
)
_WINDOW_DAYS = re.compile(
    r"\b(?:last|past|previous|within)?\s*(\d{1,4})[- ]?days?\b", re.IGNORECASE
)

NAME_ONLY = False  # True: score only the metric name and synonyms (see design note)

# Extra words per metric that the dictionary description does not say. Keyed by metric id;
# unknown ids are ignored. Kept small and reviewed by hand.
SYNONYMS: dict[str, str] = {
    "mrr": "recurring revenue subscription monthly arr",
    "active_customers": "customers organizations paying accounts",
    "big_accounts": "enterprise accounts large customers",
    "churned_customers": "churn churned lost cancelled canceled",
    "revenue_total": "sales income collected money total",
    "revenue_this_month": "revenue collected month so far",
    "active_users": "logins logged in users engaged",
    "open_tickets": "support tickets backlog open pending",
}

# Which time phrases each metric really implements. A metric not listed accepts no time phrase.
_TIME_SCOPES: dict[str, re.Pattern[str]] = {
    "revenue_this_month": re.compile(r"\b(this month|current month|month to date|mtd)\b", re.I),
    "churned_customers": re.compile(r"\b(\d{1,4})[- ]?days?\b|\blast\s+\d+\s+days?\b", re.I),
    "active_users": re.compile(r"\b(\d{1,4})[- ]?days?\b|\blast\s+\d+\s+days?\b", re.I),
}


@dataclass(frozen=True)
class MetricMatch:
    metric_id: str
    sql: str  # rendered, still untrusted until guard_sql + run_guarded have passed
    score: float
    margin: float  # best minus runner-up, raw BM25 points
    overrides: dict[str, int] | None  # parameters the question stated; None when none stated


def _metric_docs(dictionary: Dictionary) -> list[TableDoc]:
    docs = []
    for metric_id, metric in sorted(dictionary.metrics.items()):
        text = " ".join(
            [metric_id.replace("_", " "), SYNONYMS.get(metric_id, "")]
            + ([] if NAME_ONLY else [metric.description])
        )
        docs.append(TableDoc(name=metric_id, tokens=tuple(tokenize(text))))
    return docs


def _stated_window(question: str, metric: Metric) -> dict[str, int] | None:
    """Extract 'last N days' only when the metric declares a window parameter."""
    found = _WINDOW_DAYS.search(question)
    if found is None or len(metric.parameters) != 1:
        return None
    (name,) = metric.parameters
    return {name: int(found.group(1))}


def _time_phrase_allowed(question: str, metric_id: str) -> bool:
    if not _TIME_WORDS.search(question):
        return True
    scope = _TIME_SCOPES.get(metric_id)
    return scope is not None and scope.search(question) is not None


def match_metric(question: str, dictionary: Dictionary, *, today: datetime) -> MetricMatch | None:
    """Return the one metric the question asks for, or None when it is unclear or unsupported.

    `today` is required: callers pass Settings.ref_now (the pinned date), like the other modules.
    """
    if not question.strip() or not dictionary.metrics:
        return None
    if _BREAKDOWN.search(question) or _EXTRA_CONSTRAINT.search(question):
        return None

    scores = bm25_scores(tokenize(question), _metric_docs(dictionary))
    ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    if not ranked:
        return None
    (best_id, best), runner_up = ranked[0], (ranked[1][1] if len(ranked) > 1 else 0.0)
    margin = best - runner_up
    if best < MIN_SCORE or margin < MARGIN * best:
        return None

    metric = dictionary.metrics[best_id]
    if not _time_phrase_allowed(question, best_id):
        return None
    overrides = _stated_window(question, metric)
    sql = render_metric_sql(metric, today, **(overrides or {}))
    return MetricMatch(
        metric_id=best_id, sql=sql, score=round(best, 4), margin=round(margin, 4),
        overrides=overrides,
    )  # fmt: skip
