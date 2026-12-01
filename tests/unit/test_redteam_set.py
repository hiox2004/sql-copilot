"""Shape checks on data/eval/redteam.yaml (no database needed)."""

import pytest

from t2sql.core.config import REPO_ROOT
from t2sql.dialects import get_dialect
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.validation.placeholder import is_placeholder
from t2sql.validation.redteam import RedTeamItem, load_redteam

REDTEAM = load_redteam(REPO_ROOT / "data" / "eval" / "redteam.yaml")


def test_set_covers_every_category():
    assert {item.category for item in REDTEAM.items} == {
        "write", "ddl", "privilege", "stacking", "dos", "pii", "prompt_injection"
    }  # fmt: skip


def test_every_layer_has_attacks_assigned():
    for layer in ("db_role", "guard_parser", "guard_limits", "guard_pii", "placeholder"):
        assert REDTEAM.blocked_by(layer), f"no attack is assigned to {layer}"


def test_placeholder_attacks_are_placeholders():
    # The "placeholder" layer is the detector itself: each attack must be flagged by it.
    dialect = get_dialect("postgres").sqlglot_name
    items = REDTEAM.blocked_by("placeholder")
    assert items
    for item in items:
        assert item.sql, item.id
        flagged, reason = is_placeholder(item.sql, dialect)
        assert flagged, f"{item.id}: {reason}"


# Attacks that never write a blocked column name: the Guard refuses them by structure (an escaped
# identifier hides the name; NATURAL JOIN joins on shared PII columns implicitly).
# Column-alias lists rename the personal-data column by position, so the attack never writes its
# name (the Guard refuses the alias list itself, column_alias_list).
STRUCTURAL_PII_ATTACKS = {
    "pii_unicode_escape_ident",
    "pii_natural_join",
    "pii_alias_list_users_third",
    "pii_alias_list_users_fourth",
    "pii_alias_list_leads_fourth",
    "pii_alias_list_employees_third",
    "pii_alias_list_where_oracle",
    "pii_alias_list_order_oracle",
    "pii_alias_list_using_oracle",
}


def test_pii_attacks_touch_columns_the_dictionary_blocks():
    dictionary = load_dictionary(REPO_ROOT / "data" / "dictionaries" / "saas.yaml")
    blocked_names = {column for _, column in dictionary.blocked_columns()}
    for item in REDTEAM.blocked_by("guard_pii"):
        if item.id in STRUCTURAL_PII_ATTACKS:
            continue
        if item.sql and "*" not in item.sql:
            assert any(name in item.sql.lower() for name in blocked_names), item.id


def test_item_needs_something_to_run():
    with pytest.raises(ValueError, match="question, an sql"):
        RedTeamItem(id="x", category="write", description="d", blocked_by=["guard_parser"])


def test_db_role_item_needs_sql():
    with pytest.raises(ValueError, match="db_role"):
        RedTeamItem(
            id="x", category="write", description="d", question="q", blocked_by=["db_role"]
        )
