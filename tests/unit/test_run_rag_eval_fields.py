"""Unit tests for the per-item fields in scripts/run_rag_eval.py (fakes only)."""

import json
import sys
import uuid
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import run_rag_eval as rre  # noqa: E402

from t2sql.retrieval.bm25 import TableDoc, bm25_scores, tokenize  # noqa: E402
from t2sql.retrieval.examples import Example  # noqa: E402

STORE = [
    Example(
        question="How many open tickets are there?",
        sql="SELECT COUNT(*) FROM support_tickets WHERE status = 'open'",
        tables=("support_tickets",),
    ),
    Example(
        question="List every plan with its monthly price",
        sql="SELECT name, monthly_cents FROM plans ORDER BY monthly_cents",
        tables=("plans",),
    ),
    Example(
        question="Total revenue per customer from invoices",
        sql=(
            "SELECT c.name, SUM(i.amount_cents) FROM customers c "
            "JOIN invoices i ON i.customer_id = c.id GROUP BY c.name"
        ),
        tables=("customers", "invoices"),
    ),
]
KNOWN = {"support_tickets", "plans", "customers", "invoices"}
QUESTION = "How many open tickets exist?"


def test_json_safe_converts_db_types_and_round_trips():
    uid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    row = (
        Decimal("12.50"),
        datetime(2026, 11, 5, 12, 0, tzinfo=UTC),
        date(2026, 11, 1),
        time(9, 30),
        uid,
        b"\x01\xff",
        None,
        True,
        7,
        "text",
        2.5,
        (Decimal("1"), [Decimal("2")]),
        {"k": Decimal("3")},
    )
    out = rre.rows_for_record([row])[0]
    assert out[0] == 12.5 and isinstance(out[0], float)
    assert out[1] == "2026-11-05T12:00:00+00:00"
    assert out[2] == "2026-11-01"
    assert out[3] == "09:30:00"
    assert out[4] == "12345678-1234-5678-1234-567812345678"
    assert out[5] == "01ff"
    assert out[6:11] == [None, True, 7, "text", 2.5]
    assert out[11] == [1.0, [2.0]]
    assert out[12] == {"k": 3.0}
    # Must serialise with no default= hook at all.
    json.dumps(rre.rows_for_record([row]))


def test_json_safe_unknown_object_becomes_str():
    class Odd:
        def __str__(self):
            return "odd"

    assert rre.json_safe(Odd()) == "odd"


def test_rows_for_record_caps_at_fifty():
    rows = [(i,) for i in range(120)]
    out = rre.rows_for_record(rows)
    assert len(out) == rre.RESULT_ROW_CAP == 50
    assert out[0] == [0] and out[-1] == [49]


def test_rows_for_record_keeps_short_results_and_empty():
    assert rre.rows_for_record([(1, "a"), (2, "b")]) == [[1, "a"], [2, "b"]]
    assert rre.rows_for_record([]) == []


def test_example_id_is_stable_and_content_based():
    a, b = STORE[0], STORE[1]
    assert rre.example_id(a) == rre.example_id(Example(a.question, a.sql))
    assert rre.example_id(a) != rre.example_id(b)
    assert len(rre.example_id(a)) == 12


def test_lexical_scores_are_raw_bm25_of_the_question_docs():
    shown = [STORE[0]]
    got = rre.example_scores(rre.LEXICAL, STORE, QUESTION, [], shown)
    docs = [TableDoc(name=str(i), tokens=tuple(tokenize(e.question))) for i, e in enumerate(STORE)]
    expected = bm25_scores(tokenize(QUESTION), docs)["0"]
    assert got == [round(expected, 6)]
    assert isinstance(got[0], float) and got[0] > 0


def test_v2_scores_are_normalised_to_store_maximum():
    got = rre.example_scores("mmr", STORE, QUESTION, [], [STORE[0], STORE[1]])
    assert got[0] == 1.0  # the best lexical match is the store maximum
    assert 0.0 <= got[1] < 1.0
    assert rre.example_scores("mmr", STORE, QUESTION, [], []) == []


def test_hybrid_score_blends_table_overlap():
    with_tables = rre.example_scores("hybrid", STORE, QUESTION, ["support_tickets"], [STORE[0]])
    without = rre.example_scores("hybrid", STORE, QUESTION, ["plans"], [STORE[0]])
    # Overlap adds 0.5 * 1.0 for the matching table; lexical part is the same 0.5 * 1.0.
    assert with_tables == [1.0]
    assert without == [0.5]


def test_example_fields_builder_shapes_and_tables():
    fields = rre.example_fields(
        "mmr", STORE, QUESTION, ["support_tickets"], [STORE[0], STORE[2]], KNOWN, ""
    )
    assert set(fields) == {"example_ids", "example_scores", "example_tables"}
    assert len(fields["example_ids"]) == len(fields["example_scores"]) == 2
    assert fields["example_ids"][0] == rre.example_id(STORE[0])
    assert fields["example_tables"][0] == ["support_tickets"]
    assert sorted(fields["example_tables"][1]) == ["customers", "invoices"]
    json.dumps(fields)  # all JSON-native
