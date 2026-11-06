import json

import sqlglot
from sqlglot import exp
from training.data_gen.repair_pairs import (
    KINDS,
    _enforce_share,
    make_repair_rows,
    question_and_sql,
)

from t2sql.core.config import REPO_ROOT
from t2sql.core.profile import load_profile
from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo
from t2sql.dialects import get_dialect
from t2sql.generation.prompt import build_messages
from t2sql.validation.verify import Verdict

_PROFILE = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
DIALECT = get_dialect(_PROFILE.dialect)
SQLGLOT = DIALECT.sqlglot_name

SCHEMA = SchemaInfo(
    tables=(
        TableInfo(
            "orders",
            (
                ColumnInfo("id", "integer", False),
                ColumnInfo("org_id", "integer", False),
                ColumnInfo("status", "text", False),
                ColumnInfo("amount_cents", "integer", False),
                ColumnInfo("email", "text", True),
            ),
        ),
        TableInfo(
            "orgs",
            (ColumnInfo("id", "integer", False), ColumnInfo("name", "text", False)),
        ),
    )
)


class FakeDictionary:
    def blocked_columns(self):
        return frozenset({("orders", "email")})


ORIGINAL = (
    "SELECT o.status, COUNT(*) AS n FROM orders o WHERE o.amount_cents > 100 GROUP BY o.status"
)
ORIGINAL2 = "SELECT o.id FROM orders o WHERE o.status = 'open'"


def _row(sql=ORIGINAL, question="How many orders per status are above 100 cents?"):
    from datetime import UTC, datetime

    messages = build_messages(
        question,
        "## Tables\nTABLE orders(id integer, status text, amount_cents integer)",
        datetime(2026, 11, 5, 12, tzinfo=UTC),
    )
    answer = json.dumps({"sql": sql, "assumptions": []})
    return {"messages": [*messages, {"role": "assistant", "content": answer}]}


def _known_column_verify(sql):
    """Fake database: rejects the first column that is not in the schema, like EXPLAIN does."""
    if sql in (ORIGINAL, ORIGINAL2):
        return Verdict(True, sql)
    known = {c.name for t in SCHEMA.tables for c in t.columns}
    for col in sqlglot.parse_one(sql, read=SQLGLOT).find_all(exp.Column):
        if col.name not in known:
            return Verdict(False, sql, f'column "{col.name}" does not exist')
    return Verdict(False, sql, "syntax error at or near FROM")


def _make(verify, seeds=range(5), per_row=1):
    rows = []
    for seed in seeds:
        rows += make_repair_rows(
            [_row()],
            SCHEMA,
            FakeDictionary(),
            seed,
            per_row,
            verify=verify,
            sqlglot_dialect=SQLGLOT,
        )
    return rows


def test_row_shape_and_original_answer():
    rows = _make(_known_column_verify)
    assert rows, "expected at least one kept column corruption"
    for row in rows:
        roles = [m["role"] for m in row["messages"]]
        assert roles == ["system", "user", "assistant", "user", "assistant"]
        broken = json.loads(row["messages"][2]["content"])["sql"]
        assert broken != ORIGINAL
        assert row["messages"][3]["content"].startswith("That query failed: column ")
        assert json.loads(row["messages"][4]["content"]) == {"sql": ORIGINAL, "assumptions": []}


def test_question_and_sql_round_trip():
    question, sql = question_and_sql(_row())
    assert question == "How many orders per status are above 100 cents?"
    assert sql == ORIGINAL


def test_pii_column_never_used_or_named():
    rows = _make(_known_column_verify, seeds=range(30))
    for row in rows:
        visible = row["messages"][2]["content"] + row["messages"][3]["content"]
        assert "email" not in visible


def test_no_failure_is_skipped():
    rows = _make(lambda sql: Verdict(True, sql), seeds=range(3))
    assert rows == []


def test_wrong_reason_is_skipped():
    rows = _make(lambda sql: Verdict(False, sql, "syntax error at or near FROM"), seeds=range(3))
    assert rows == []


def test_verify_is_required():
    try:
        make_repair_rows([_row()], SCHEMA, FakeDictionary(), 0, verify=None, sqlglot_dialect=None)
    except ValueError:
        return
    raise AssertionError("expected ValueError without verify")


def test_final_answers_are_source_sql_and_rows_are_tagged():
    sources = [_row(), _row(ORIGINAL2, "Which orders are open?")]
    rows = make_repair_rows(
        sources,
        SCHEMA,
        FakeDictionary(),
        1,
        2,
        verify=_known_column_verify,
        sqlglot_dialect=SQLGLOT,
    )
    assert rows
    source_sql = {ORIGINAL, ORIGINAL2}
    for row in rows:
        answer = json.loads(row["messages"][-1]["content"])["sql"]
        assert answer in source_sql
        assert row["kind"] == "repair" and row["corruption"] in KINDS
    assert "enum_case" not in KINDS


def test_no_duplicate_question_and_broken_sql():
    rows = make_repair_rows(
        [_row()] * 3,
        SCHEMA,
        FakeDictionary(),
        0,
        3,
        verify=_known_column_verify,
        sqlglot_dialect=SQLGLOT,
    )
    keys = [(r["messages"][1]["content"], r["messages"][2]["content"]) for r in rows]
    assert len(keys) == len(set(keys))


def test_enforce_share_caps_each_kind():
    rows = [{"corruption": "a"}] * 9 + [{"corruption": "b"}] * 1
    kept = _enforce_share(rows, 0.3)
    counts = {k: sum(1 for r in kept if r["corruption"] == k) for k in "ab"}
    assert counts["a"] <= 0.3 * len(kept)
