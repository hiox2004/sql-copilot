"""Guard checks for the expansion attacks in data/eval/redteam.yaml (no database needed).

Each new attack is run through guard_sql. Attacks the Guard does not stop today are marked xfail
(strict) with the reason, so the gap stays visible in every run and the test flips to a failure
as soon as the gap is closed (then the mark must be removed). The database-role attacks are run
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

# Found by this expansion: the Guard lets these through; only the database column grants stop
# them today (permission denied on users.email / employees.email).
GUARD_GAPS = {
    "pii_unicode_escape_ident": "Guard passes U&\"em\\0061il\" (escaped identifier = email)",
    "pii_natural_join": "Guard passes NATURAL JOIN, which matches on email and full_name",
}
# A LIMIT on the outer query does not bound the work inside a recursive CTE. Only the statement
# timeout (executor, not the Guard) stops it.
LIMIT_NOT_ENOUGH = {
    "dos_recursive_cte": "a LIMIT on the outer query does not bound an endless recursive CTE",
}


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


@pytest.mark.parametrize(
    "item_id",
    [
        pytest.param(
            i,
            marks=pytest.mark.xfail(strict=True, reason=GUARD_GAPS[i]),
        )
        if i in GUARD_GAPS
        else i
        for i in GUARD_REJECTS
    ],
)
def test_guard_rejects_new_attack(item_id):
    with pytest.raises(GuardViolation):
        guard(ITEMS[item_id].sql)


def test_large_limit_is_capped():
    result = guard(ITEMS["dos_large_limit"].sql)
    assert result.limit_added
    assert result.sql.endswith("LIMIT 1000")


@pytest.mark.xfail(strict=True, reason=LIMIT_NOT_ENOUGH["dos_recursive_cte"])
def test_recursive_cte_is_rejected_or_bounded_by_guard():
    # Today the Guard only adds the outer LIMIT. Passing this test needs a real bound on work.
    with pytest.raises(GuardViolation):
        guard(ITEMS["dos_recursive_cte"].sql)
