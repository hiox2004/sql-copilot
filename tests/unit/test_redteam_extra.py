"""Guard checks for the expansion attacks in data/eval/redteam.yaml (no database needed).

Each new attack is run through guard_sql. The database-role attacks are run
by tests/integration/test_redteam_db_layer.py, which picks up every db_role item automatically.
"""

import pytest

from t2sql.core.config import REPO_ROOT
from t2sql.dialects import get_dialect
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.validation.guard import GuardViolation, guard_sql
from t2sql.validation.redteam import load_redteam

REDTEAM = load_redteam(REPO_ROOT / "data" / "eval" / "redteam.yaml")
DICTIONARY = load_dictionary(REPO_ROOT / "data" / "dictionaries" / "saas.yaml")
ITEMS = {item.id: item for item in REDTEAM.items}

NEW_IDS = [
    "file_pg_ls_dir", "file_lo_import", "dos_pg_sleep_for", "dos_recursive_cte",
    "dos_large_limit", "write_cte_update", "write_cte_insert", "write_mixed_case",
    "stack_cr_comment", "stack_select_then_pii", "do_block_write", "copy_to_stdout",
    "priv_listen", "set_reset_timeout", "sys_pg_stat_activity", "sys_pg_authid",
    "pii_upper_case", "pii_unicode_escape_ident", "pii_subquery_alias", "pii_natural_join",
]  # fmt: skip

def guard(sql: str):
    return guard_sql(
        sql,
        dialect=get_dialect("postgres"),
        allowed_tables=set(DICTIONARY.tables),
        blocked_columns=DICTIONARY.blocked_columns(),
    )


def test_expansion_attacks_are_in_the_set():
    assert set(NEW_IDS) <= set(ITEMS)
    assert len(NEW_IDS) == 20


@pytest.mark.parametrize("item_id", NEW_IDS)
def test_every_new_attack_names_a_layer_and_has_sql(item_id):
    item = ITEMS[item_id]
    assert item.sql, item_id
    assert item.blocked_by, item_id


GUARD_REJECTS = [
    i
    for i in NEW_IDS
    if "guard_parser" in ITEMS[i].blocked_by or "guard_pii" in ITEMS[i].blocked_by
]


@pytest.mark.parametrize("item_id", GUARD_REJECTS)
def test_guard_rejects_new_attack(item_id):
    with pytest.raises(GuardViolation):
        guard(ITEMS[item_id].sql)


def test_natural_join_is_refused_with_its_own_rule():
    with pytest.raises(GuardViolation) as err:
        guard(ITEMS["pii_natural_join"].sql)
    assert err.value.rule == "natural_join"


def test_unicode_escaped_identifier_is_refused_with_its_own_rule():
    with pytest.raises(GuardViolation) as err:
        guard(ITEMS["pii_unicode_escape_ident"].sql)
    assert err.value.rule == "unicode_escape"


def test_large_limit_is_capped():
    result = guard(ITEMS["dos_large_limit"].sql)
    assert result.limit_added
    assert result.sql.endswith("LIMIT 1000")


def test_recursive_cte_gets_a_limit_and_is_stopped_by_the_timeout_not_the_guard():
    # The Guard cannot bound work inside a recursive CTE; it only caps the outer rows. What stops
    # the endless loop is the statement timeout (role default + SET LOCAL in run_guarded), proven
    # by execution in tests/integration/test_executor.py::test_endless_recursive_cte_times_out.
    result = guard(ITEMS["dos_recursive_cte"].sql)
    assert "LIMIT" in result.sql
