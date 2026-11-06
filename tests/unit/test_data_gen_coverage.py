"""Unit tests for training/data_gen/coverage.py and augment.py (no database needed)."""

from __future__ import annotations

import json

from training.data_gen import augment, coverage

from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo


def _row(question: str, sql: str) -> dict:
    user = "## Business rules\n- rule\n\n## Question\n" + question
    answer = json.dumps({"sql": sql, "assumptions": []})
    return {
        "messages": [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": user},
            {"role": "assistant", "content": answer},
        ]
    }


ROWS = [
    _row("How many active users do we have in the last 30 days?",
         "SELECT COUNT(*) AS n FROM users WHERE role = 'admin'"),
    _row("List all organizations with their country.",
         "SELECT name, country FROM organizations"),
    _row("Show the top 3 customers by revenue.",
         "SELECT o.name FROM organizations o JOIN users u ON u.org_id = o.id"),
    _row("Count the open tickets per priority.",
         "SELECT priority, COUNT(*) FROM support_tickets GROUP BY priority"),
    _row("What is the monthly total of payments?",
         "SELECT SUM(amount_cents) FROM payments WHERE status = 'succeeded'"),
    _row("Which plans are public?", "SELECT name FROM plans WHERE is_public = TRUE"),
]
SYNONYMS = [("organizations", ["customers", "companies", "clients"]),
            ("users", ["people", "accounts"])]
PII = {"email", "phone number", "first name"}
GOLDEN = ["Show me every purchase made by customers in Germany"]


def test_augment_is_deterministic():
    a = augment.augment_questions(ROWS, seed=3, synonyms=SYNONYMS, pii=PII, golden=GOLDEN)
    b = augment.augment_questions(ROWS, seed=3, synonyms=SYNONYMS, pii=PII, golden=GOLDEN)
    assert a == b
    assert a, "expected at least one paraphrase"


def test_sql_unchanged_and_originals_untouched():
    before = json.dumps(ROWS, sort_keys=True)
    out = augment.augment_questions(ROWS, seed=1, synonyms=SYNONYMS, pii=PII, golden=GOLDEN)
    assert json.dumps(ROWS, sort_keys=True) == before
    sqls_in = {json.loads(r["messages"][-1]["content"])["sql"] for r in ROWS}
    for row in out:
        assert json.loads(row["messages"][-1]["content"])["sql"] in sqls_in
        assert row["messages"][0] == ROWS[0]["messages"][0]


def test_no_pii_wording_and_pii_rows_skipped():
    rows = ROWS + [_row("Show the email of every user.", "SELECT id FROM users")]
    out = augment.augment_questions(rows, seed=0, synonyms=SYNONYMS, pii=PII, golden=GOLDEN)
    for row in out:
        question = row["messages"][1]["content"].split("## Question\n")[-1].lower()
        assert "email" not in question
        assert "phone number" not in question


def test_cap_respected_and_no_duplicates_of_originals():
    out = augment.augment_questions(ROWS, per_row=5, seed=0, synonyms=SYNONYMS, pii=PII,
                                    golden=GOLDEN)
    assert len(out) <= len(ROWS)  # growth capped at 2x overall
    originals = {augment._norm(augment._question(r)) for r in ROWS}
    produced = [augment._norm(augment._question(r)) for r in out]
    assert not originals & set(produced)
    assert len(produced) == len(set(produced))


def test_golden_questions_never_produced():
    golden = augment.golden_questions()
    out = augment.augment_questions(ROWS, per_row=4, seed=0, synonyms=SYNONYMS, pii=PII,
                                    golden=golden)
    gold = [augment._norm(g) for g in golden]
    import difflib

    for row in out:
        key = augment._norm(augment._question(row))
        assert all(difflib.SequenceMatcher(None, key, g).ratio() <= 0.9 for g in gold)


def test_coverage_counts_on_small_schema():
    schema = SchemaInfo(
        tables=(
            TableInfo(name="users", columns=(ColumnInfo("id", "integer", False),
                                             ColumnInfo("role", "text", True))),
            TableInfo(name="plans", columns=(ColumnInfo("is_public", "boolean", True),)),
        )
    )
    pairs = [(q, json.loads(r["messages"][-1]["content"])["sql"]) for q, r in
             zip(["q1", "q2"], [ROWS[0], ROWS[1]], strict=True)]
    report = coverage.analyse(pairs, schema, frozenset())
    assert report["never_tables"] == ["plans"]
    assert "plans.is_public" in report["never_cols"]
    assert report["rows"] == 2
