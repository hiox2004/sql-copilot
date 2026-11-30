"""Ambiguity check: ask ONE clarifying question when a vague business word has no defined meaning.

Only words that the agreed definitions (CLAUDE.md "Business definitions") and the data
dictionary do NOT define are checked: recent, recently, best, good, bad, popular, important,
high value, and a bare "top" (no count). Each vague word is only a trigger when the question
gives no cue that resolves it:

  - Defined phrases are removed from the question before any vague word is searched. The
    phrases are every dictionary term with a note, every dictionary metric name, and the
    CLAUDE.md terms (MRR, churn, revenue, active user, open tickets, this month, big account).
    So a defined term can never trigger a clarification.
  - "recent" / "recently" is resolved by any time phrase or a number.
  - "best", "good", "bad", "popular", "important", "high value", "top" are resolved by a number,
    or by a defined measure in the question ("top customers by MRR").

Conservative on purpose: at most one question per request, and nothing is asked when a
resolving cue exists. False clarifications annoy users; `scripts/audit/eval_trust_offline.py`
reports how often the rule fires on the golden dev questions.

Pure Python, no model call, no database access.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from t2sql.core.dictionary_models import Dictionary

# Terms the agreed definitions give a meaning, in case the dictionary lacks them.
CLAUDE_DEFINED_TERMS = (
    "mrr",
    "churn",
    "churned",
    "churning",
    "revenue",
    "active user",
    "active users",
    "open tickets",
    "open ticket",
    "this month",
    "big account",
    "big accounts",
    "enterprise",
)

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


@dataclass(frozen=True)
class _Vague:
    word: str
    pattern: re.Pattern[str]
    question: str
    # "time": resolved by a time cue or a number. "measure": by a number or a defined measure.
    resolves: str


_VAGUE: tuple[_Vague, ...] = (
    _Vague(
        "recent",
        re.compile(r"(?<!\w)recent(?:ly)?(?!\w)", re.I),
        "By 'recent', do you mean the last 7 days, the last 30 days, or a specific date range?",
        "time",
    ),
    _Vague(
        "best",
        re.compile(r"(?<!\w)best(?!\w)", re.I),
        "What does 'best' mean here: the highest revenue, MRR, order count, or something else?",
        "measure",
    ),
    _Vague(
        "good",
        re.compile(r"(?<!\w)good(?!\w)", re.I),
        "What does 'good' mean here: a measure you want to rank by, such as MRR or revenue?",
        "measure",
    ),
    _Vague(
        "bad",
        re.compile(r"(?<!\w)bad(?!\w)", re.I),
        "What does 'bad' mean here: a measure you want to rank by, such as churn or open tickets?",
        "measure",
    ),
    _Vague(
        "popular",
        re.compile(r"(?<!\w)popular(?!\w)", re.I),
        "What does 'popular' mean here: the most orders, the most logins, or something else?",
        "measure",
    ),
    _Vague(
        "important",
        re.compile(r"(?<!\w)important(?!\w)", re.I),
        "What does 'important' mean here: a measure you want to rank by, such as MRR?",
        "measure",
    ),
    _Vague(
        "high value",
        re.compile(r"(?<!\w)high[- ]value(?!\w)", re.I),
        "What does 'high value' mean here: the top MRR, the top revenue, or a dollar threshold?",
        "measure",
    ),
    _Vague(
        "top",
        re.compile(r"(?<!\w)top(?!\w)(?!\s+(?:" + NUMBER_WORDS + r"|\d))", re.I),
        "How many do you want, and ranked by what: MRR, revenue, or something else?",
        "measure",
    ),
)


def _defined_phrases(dictionary: Dictionary | None) -> list[str]:
    phrases = list(CLAUDE_DEFINED_TERMS)
    if dictionary is not None:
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
        re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", lowered)
        for phrase in phrases
        if phrase not in {"customer", "client", "ticket", "lead"}
    )


def detect_ambiguity(question: str, dictionary: Dictionary | None) -> str | None:
    """One clarifying question for the first unresolved vague word, or None.

    `dictionary` may be None; the CLAUDE.md terms still count as defined.
    """
    if not question or not question.strip():
        return None
    phrases = _defined_phrases(dictionary)
    scanned = _strip_defined(question, phrases)
    measure_defined = _defined_measure_present(question, phrases)
    # Cues are read from the full question: a defined phrase such as "this month" is a cue.
    has_number = NUMBER_CUE.search(question) is not None
    for vague in _VAGUE:
        match = vague.pattern.search(scanned)
        if match is None:
            continue
        if has_number:
            continue
        if vague.resolves == "time" and TIME_CUE.search(question):
            continue
        if vague.resolves == "measure" and measure_defined:
            continue
        return vague.question
    return None
