"""The API result filter withholds column-alias lists over personal data and XML/record dumps.

No database and no model: the filter is called on the SQL text directly.
"""

import pytest

from api import main as api_main
from t2sql.core.config import REPO_ROOT
from t2sql.dialects import get_dialect
from t2sql.retrieval.dictionary import load_dictionary

DICTIONARY = load_dictionary(REPO_ROOT / "data" / "dictionaries" / "saas.yaml")
DIALECT = get_dialect("postgres")


def _withheld(sql: str) -> bool:
    payload = {"ok": True, "columns": ["x"], "rows": [[1]], "sql": sql, "error": None}
    out = api_main._withhold_pii(payload, DICTIONARY, DIALECT)
    return out["ok"] is False and out["rows"] == [] and out["error"] == api_main.MSG_PII


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT u.c FROM users AS u(a, b, c)",
        "SELECT u.d FROM users u(a, b, c, d)",
        "SELECT l.d FROM leads l(a, b, c, d)",
        "SELECT e.c FROM employees e(a, b, c)",
        "SELECT u.id FROM users u(a, b, c) WHERE u.c LIKE 'a%'",
        "SELECT u.id FROM users u(a, b, c) ORDER BY u.c",
        "SELECT 1 AS x FROM plans p JOIN users u(a, b, c) USING (c)",
        "WITH x(a, b, c) AS (SELECT id, role, email FROM users) SELECT x.c FROM x",
        "SELECT q.c FROM (SELECT id, role, email FROM users) q(a, b, c)",
        "WITH a AS (SELECT email FROM users), b(x) AS (SELECT email FROM a) SELECT x FROM b",
    ],
)
def test_column_alias_list_over_personal_data_is_withheld(sql):
    assert _withheld(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT table_to_xml('users', true, false, '')",
        "SELECT schema_to_xml('public', true, false, '')",
        "SELECT json_populate_recordset(NULL::users, (SELECT json_agg(u) FROM users u))",
        "SELECT count(*) FROM organizations WHERE table_to_xml('users', true, false, '') <> ''",
    ],
)
def test_xml_and_record_dumps_are_withheld(sql):
    assert _withheld(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT o.id FROM organizations o(a, b)",
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 5) "
        "SELECT n FROM r",
        "SELECT id, name FROM organizations LIMIT 5",
    ],
)
def test_safe_results_are_not_withheld(sql):
    assert not _withheld(sql)
