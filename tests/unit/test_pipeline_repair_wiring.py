"""The retry message gets a table retrieval dropped, and never a personal column."""

import json

from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo
from t2sql.generation.client import Completion
from t2sql.graph.pipeline import repair_hinter
from t2sql.graph.repair import generate_with_repair
from t2sql.validation.verify import Verdict, widen_tables

BLOCKED = {("users", "email")}


def t(name, *cols):
    return TableInfo(name, tuple(ColumnInfo(c, "text", False) for c in cols))


SCHEMA = SchemaInfo(
    (
        t("users", "id", "email", "org_id"),
        t("orders", "id", "customer_id"),
        t("invoices", "id", "total_cents"),
    )
)


def reply(sql):
    return Completion(json.dumps({"sql": sql, "tables_used": [], "assumptions": []}), 1.0, 1, 1)


def test_unquoted_and_from_clause_relation_names_are_matched():
    for error in (
        "relation invoices does not exist",
        'relation "invoices" does not exist',
        'missing FROM-clause entry for table "invoices"',
        "missing FROM-clause entry for table invoices",
    ):
        assert widen_tables(error, SCHEMA, shown={"orders"}) == ["invoices"], error


def test_retry_message_gets_dropped_table_columns_and_no_pii():
    messages_seen = []
    replies = [reply("SELECT id FROM invoices"), reply("SELECT id FROM invoices LIMIT 1")]

    def ask(messages):
        messages_seen.append(messages)
        return replies.pop(0)

    def verify(sql):
        if sql.endswith("LIMIT 1"):
            return Verdict(True, sql)
        return Verdict(False, sql, 'relation "invoices" does not exist')

    result = generate_with_repair(
        [{"role": "user", "content": "q"}],
        ask=ask,
        verify=verify,
        hint=repair_hinter(SCHEMA, sqlglot_dialect="", blocked=BLOCKED, shown={"orders", "users"}),
    )
    assert result.ok
    retry_text = "\n".join(m["content"] for m in messages_seen[1])
    assert "invoices was missing from your first context" in retry_text
    assert "columns: id, total_cents" in retry_text
    assert "email" not in retry_text


def test_hinter_without_retrieval_is_unchanged():
    error = 'relation "invoices" does not exist'
    plain = repair_hinter(SCHEMA, sqlglot_dialect="", blocked=BLOCKED, shown=None)
    from t2sql.validation.verify import repair_hint

    assert plain(error, "SELECT 1 FROM invoices") == repair_hint(
        error, "SELECT 1 FROM invoices", SCHEMA, sqlglot_dialect="", blocked_columns=BLOCKED
    )
