"""The PII result filter fails closed when one alias names two tables (no DB, no model)."""

import pytest

from api import main as api_main
from t2sql.core.config import REPO_ROOT
from t2sql.dialects import get_dialect
from t2sql.retrieval.dictionary import load_dictionary

DICTIONARY = load_dictionary(REPO_ROOT / "data/dictionaries/saas.yaml")
DIALECT = get_dialect("postgres")


def _withheld(sql: str) -> bool:
    payload = {"ok": True, "columns": ["x"], "rows": [[1]], "sql": sql, "error": None}
    out = api_main._withhold_pii(payload, DICTIONARY, DIALECT)
    return out["ok"] is False and out["rows"] == [] and out["error"] == api_main.MSG_PII


@pytest.mark.parametrize(
    "sql",
    [
        # The review's example: the last `u` (orders) used to win, so users.* went unchecked.
        "SELECT * FROM users u WHERE EXISTS (SELECT 1 FROM orders u WHERE u.id = 1)",
        # Reused alias, no pii table at all: still fails closed (the scope is ambiguous).
        "SELECT o.id FROM orders o WHERE EXISTS (SELECT 1 FROM organizations o WHERE o.id = 1)",
        "SELECT u.id FROM users u JOIN orders u ON u.id = 1",
    ],
)
def test_reused_alias_for_two_tables_is_withheld(sql):
    assert _withheld(sql)


def test_same_alias_for_the_same_table_is_not_a_conflict():
    # One table twice under one alias is not ambiguous; with no pii column read, nothing is hidden.
    assert not _withheld("SELECT o.id FROM orders o JOIN orders o2 ON o2.id = o.id")


def test_unique_aliases_keep_the_normal_rules():
    assert not _withheld("SELECT u.id FROM users u WHERE EXISTS (SELECT 1 FROM users u2)")
    assert _withheld("SELECT u.email FROM users u WHERE EXISTS (SELECT 1 FROM orders o)")
