"""Ambiguity check: ask ONE clarifying question when a vague business word has no defined meaning.

The vague words, their clarifying questions and the phrases the business has already defined come
from the dictionary's `checks.ambiguity` (see core/dictionary_models.py). A dictionary with no
such section never asks a question. When `dictionary` is None, the active profile's dictionary
is used.

Each vague word is only a trigger when the question gives no cue that resolves it:

  - Defined phrases are removed from the question before any vague word is searched. The
    phrases are the dictionary's defined_terms, every dictionary term with a note, and every
    dictionary metric name. So a defined term can never trigger a clarification.
  - A word with resolves "time" is resolved by any time phrase or a number.
  - A word with resolves "measure" is resolved by a number, or by a defined measure in the
    question ("top customers by MRR").

Conservative on purpose: at most one question per request, and nothing is asked when a
resolving cue exists. False clarifications annoy users; `scripts/audit/eval_trust_offline.py`
reports how often the rule fires on the golden dev questions.

Pure Python, no model call, no database access.
"""

from __future__ import annotations

import re
from functools import lru_cache

from t2sql.core.dictionary_models import Dictionary
from t2sql.retrieval.active_dictionary import resolve_dictionary

NUMBER_WORDS = (
    "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fourteen|twenty|thirty|"
    "fifty|hundred|thousand"
)
NUMBER_CUE = re.compile(r"\d|(?<!\w)(?:" + NUMBER_WORDS + r")(?!\w)", re.I)
TIME_CUE = re.compile(
    r"(?<!\w)(last|past|since|within|between|from|before|after|today|yesterday|week|weeks|"
    r"month|months|year|years|quarter|day|days|daily|weekly|monthly|yearly|annual)(?!\w)",
    re.I,
)


@lru_cache(maxsize=256)
def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


def _defined_phrases(dictionary: Dictionary) -> list[str]:
    phrases = list(dictionary.checks.ambiguity.defined_terms)
    for name, term in dictionary.terms.items():
        if term.note:
            phrases.append(name)
    for name in dictionary.metrics:
        phrases.append(name.replace("_", " "))
    # Longest first, so "active users" is removed before "active user" can match part of it.
    return sorted({p.lower() for p in phrases}, key=len, reverse=True)


def _strip_defined(question: str, phrases: list[str]) -> str:
    """Blank out defined phrases (whole words only) so vague words inside them never match."""
    out = question
    for phrase in phrases:
        pattern = re.compile(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", re.I)
        out = pattern.sub(lambda m: " " * len(m.group(0)), out)
    return out


def _defined_measure_present(question: str, phrases: list[str]) -> bool:
    lowered = question.lower()
    return any(
        re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", lowered) for phrase in phrases
    )


def detect_ambiguity(question: str, dictionary: Dictionary | None = None) -> str | None:
    """One clarifying question for the first unresolved vague word, or None.

    `dictionary` may be None: then the active profile's dictionary is used.
    """
    if not question or not question.strip():
        return None
    dictionary = resolve_dictionary(dictionary)
    vague_terms = dictionary.checks.ambiguity.vague_terms
    if not vague_terms:
        return None
    phrases = _defined_phrases(dictionary)
    scanned = _strip_defined(question, phrases)
    measure_defined = _defined_measure_present(question, phrases)
    # Cues are read from the full question: a defined phrase such as "this month" is a cue.
    has_number = NUMBER_CUE.search(question) is not None
    for term in vague_terms:
        if _rx(term.pattern).search(scanned) is None:
            continue
        if has_number:
            continue
        if term.resolves == "time" and TIME_CUE.search(question):
            continue
        if term.resolves == "measure" and measure_defined:
            continue
        return term.question
    return None
