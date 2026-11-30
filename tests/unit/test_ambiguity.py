"""Ambiguity check: vague words trigger one question; defined terms and resolved cues never do."""

from __future__ import annotations

import pytest

from t2sql.core.config import REPO_ROOT
from t2sql.retrieval.ambiguity import detect_ambiguity
from t2sql.retrieval.dictionary import load_dictionary

DICT = load_dictionary(REPO_ROOT / "data" / "dictionaries" / "saas.yaml")


@pytest.mark.parametrize(
    "question",
    [
        "show recent payments",
        "recently canceled subscriptions",
        "top customers",
        "who are our best customers",
        "good customers",
        "bad accounts",
        "popular products",
        "important support tickets",
        "high value customers",
        "high-value customers",
    ],
)
def test_vague_words_trigger_one_question(question):
    text = detect_ambiguity(question, DICT)
    assert text is not None
    assert text.endswith("?")


@pytest.mark.parametrize(
    "question",
    [
        "top 5 customers",
        "top five customers by MRR",
        "top customers by MRR",
        "best customers by revenue",
        "recent payments in the last 7 days",
        "recent payments this month",
        "recent churn in the last 30 days",
        "good customers, 10 most recent",
        "what is MRR",
        "what is MRR this month",
        "how many customers churned in the last 30 days",
        "how many active users are there",
        "list the open tickets",
        "what is revenue this month",
        "how many big accounts are there",
        "active user count last 7 days",
        "list all customers",
    ],
)
def test_defined_terms_and_resolved_cues_do_not_trigger(question):
    assert detect_ambiguity(question, DICT) is None


def test_defined_phrase_is_never_scanned_for_vague_words():
    # "high value" is not defined, but a defined phrase next to it must not hide or fake a match.
    assert detect_ambiguity("list big accounts", DICT) is None


def test_works_without_dictionary_using_claude_definitions():
    assert detect_ambiguity("what is our MRR this month", None) is None
    assert detect_ambiguity("show recent payments", None) is not None


def test_empty_question_gives_no_question():
    assert detect_ambiguity("", DICT) is None
    assert detect_ambiguity("   ", DICT) is None


def test_question_names_the_vague_word_it_asks_about():
    text = detect_ambiguity("show recent payments", DICT)
    assert "recent" in text
