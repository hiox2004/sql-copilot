"""Business rules live in the dictionary, not in Python.

These tests pin three things:
  1. the checker modules contain no saas table, column or status literals (a grep, so a literal
     that sneaks back in fails the build);
  2. a dictionary without a `checks:` section makes every checker silent (northwind);
  3. the dictionary models reject malformed rules (unknown fields, wrong flag events, bad regex).
"""

from __future__ import annotations

import copy
import re
from datetime import UTC, datetime

import pytest
import yaml

from t2sql.core.config import REPO_ROOT
from t2sql.core.dictionary_models import Dictionary
from t2sql.core.trust import decide_state
from t2sql.retrieval.ambiguity import detect_ambiguity
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.retrieval.metric_match import match_metric
from t2sql.validation.definition_check import Flag, check_definitions
from t2sql.validation.units_check import check_units

SAAS = REPO_ROOT / "data" / "dictionaries" / "saas.yaml"
NORTHWIND = REPO_ROOT / "data" / "dictionaries" / "northwind.yaml"
CHECKER_MODULES = [
    REPO_ROOT / "src" / "t2sql" / "validation" / "definition_check.py",
    REPO_ROOT / "src" / "t2sql" / "validation" / "units_check.py",
    REPO_ROOT / "src" / "t2sql" / "retrieval" / "ambiguity.py",
    REPO_ROOT / "src" / "t2sql" / "retrieval" / "metric_match.py",
    REPO_ROOT / "src" / "t2sql" / "core" / "trust.py",
]
# Saas literals that were moved into saas.yaml. Whole-word match, case-sensitive.
SAAS_LITERALS = [
    "subscriptions",
    "mrr_cents",
    "amount_cents",
    "payments",
    "support_tickets",
    "login_events",
    "canceled_at",
    "occurred_at",
    "past_due",
    "succeeded",
    "churned_customers",
    "revenue_this_month",
]
TODAY_PIN = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize("path", CHECKER_MODULES, ids=lambda p: p.name)
def test_checker_module_has_no_saas_literals(path):
    source = path.read_text(encoding="utf-8")
    found = [
        word
        for word in SAAS_LITERALS
        if re.search(r"(?<![A-Za-z0-9_])" + re.escape(word) + r"(?![A-Za-z0-9_])", source)
    ]
    assert found == [], f"saas literal(s) back in {path.name}: {found}; move them to saas.yaml"


def test_saas_dictionary_has_checks_section():
    dictionary = load_dictionary(SAAS)
    assert {r.id for r in dictionary.checks.definitions} == {
        "mrr", "revenue", "open_tickets", "churn", "active_users", "this_month",
    }
    assert dictionary.checks.units.cents_suffix == "_cents"
    assert dictionary.checks.units.revenue_sources is not None
    assert dictionary.checks.units.narrow_status is not None
    assert dictionary.checks.hard_flags


def test_dictionary_without_checks_is_silent():
    """Northwind has no checks section: no business flag, no business question, no hard flag."""
    dictionary = load_dictionary(NORTHWIND)
    assert dictionary.checks.definitions == []
    mrr_sql = "SELECT SUM(mrr_cents) FROM subscriptions WHERE status = 'active'"
    assert check_definitions("What is our MRR?", mrr_sql, dictionary=dictionary) == []
    assert check_units(mrr_sql, ["x"], [], "What is our MRR?", dictionary=dictionary) == []
    assert detect_ambiguity("show recent payments", dictionary) is None
    assert detect_ambiguity("the best customers", dictionary) is None
    flags = [Flag("money_in_cents", "x"), Flag("mrr_active_only", "y")]
    verdict = decide_state(1.0, flags, answered=True, dictionary=dictionary)
    assert verdict.state == "check"
    assert not any("Hard warning" in r for r in verdict.reasons)


def test_saas_hard_flags_come_from_the_dictionary():
    verdict = decide_state(1.0, [Flag("money_in_cents", "x")], answered=True,
                           dictionary=load_dictionary(SAAS))
    assert any(r.startswith("Hard warning: A money column is in cents") for r in verdict.reasons)


def test_explicit_dictionary_and_default_agree_for_saas():
    question = "What is our MRR?"
    sql = "SELECT SUM(mrr_cents) FROM subscriptions WHERE status = 'active'"
    explicit = check_definitions(question, sql, dictionary=load_dictionary(SAAS))
    default = check_definitions(question, sql)
    assert [(f.code, f.message) for f in explicit] == [(f.code, f.message) for f in default]
    assert explicit, "the saas MRR rule should flag a status = 'active' only filter"


def test_metric_match_needs_no_hardcoded_metric_ids():
    dictionary = load_dictionary(SAAS)
    assert match_metric("How much revenue this month?", dictionary, today=TODAY_PIN) is not None


# ---- model rejects malformed rules ------------------------------------------------------------
def _raw_saas() -> dict:
    return yaml.safe_load(SAAS.read_text(encoding="utf-8"))


def _rule(raw: dict, rule_id: str) -> dict:
    return next(r for r in raw["checks"]["definitions"] if r["id"] == rule_id)


def test_unknown_field_in_a_rule_is_rejected():
    raw = _raw_saas()
    _rule(raw, "churn")["synonyms"] = ["x"]
    with pytest.raises(ValueError):
        Dictionary.model_validate(raw)


def test_rule_flags_must_match_its_shape():
    raw = _raw_saas()
    _rule(raw, "churn")["flags"].pop("window_mismatch")
    with pytest.raises(ValueError, match="flags must be exactly"):
        Dictionary.model_validate(raw)


def test_rule_regex_must_compile():
    raw = _raw_saas()
    _rule(raw, "mrr")["question"] = "(unclosed"
    with pytest.raises(ValueError, match="invalid regular expression"):
        Dictionary.model_validate(raw)


def test_rule_table_must_exist():
    raw = _raw_saas()
    _rule(raw, "churn")["table"] = "no_such_table"
    with pytest.raises(ValueError, match="unknown table"):
        Dictionary.model_validate(raw)


def test_flag_message_placeholder_must_be_known():
    raw = _raw_saas()
    bad = copy.deepcopy(raw)
    _rule(bad, "open_tickets")["flags"]["status_wrong"]["message"] = "filters {nope}"
    with pytest.raises(ValueError, match="unknown placeholder"):
        Dictionary.model_validate(bad)


def test_strings_are_strict_so_yaml_booleans_cannot_sneak_in():
    raw = _raw_saas()
    raw["checks"]["hard_flags"] = [True]
    with pytest.raises(ValueError):
        Dictionary.model_validate(raw)
