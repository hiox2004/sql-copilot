import json

import pytest

from t2sql.retrieval.examples import Example, ExampleStore
from t2sql.retrieval.examples_v2 import (
    SELECTORS,
    load_store,
    normalise_sql,
    select_examples,
    sql_shape,
)


def rec(question, sql, tables=(), pattern="", template=None):
    return {
        "question": question,
        "sql": sql,
        "tables": list(tables),
        "pattern": pattern,
        "template": template,
    }


STORE = [
    rec(
        "How many open tickets are there?",
        "SELECT COUNT(*) FROM support_tickets WHERE status = 'open'",
        ["support_tickets"],
        "count",
    ),
    rec(
        "Total revenue this month",
        "SELECT SUM(amount_cents) / 100.0 FROM payments WHERE status = 'succeeded'",
        ["payments"],
        "sum",
    ),
    rec(
        "Count tickets by status",
        "SELECT status, COUNT(*) FROM support_tickets GROUP BY status",
        ["support_tickets"],
        "group",
    ),
    rec(
        "Count tickets per agent",
        "SELECT agent_id, COUNT(*) FROM support_tickets GROUP BY agent_id",
        ["support_tickets"],
        "group",
    ),
    rec(
        "Which customers never paid an invoice",
        "SELECT c.id FROM customers c WHERE NOT EXISTS "
        "(SELECT 1 FROM invoices i WHERE i.customer_id = c.id)",
        ["customers", "invoices"],
        "anti_join",
    ),
    rec(
        "Top 5 plans by monthly price",
        "SELECT name FROM plans ORDER BY price_cents DESC LIMIT 5",
        ["plans"],
        "top_n",
    ),
]


def test_lexical_matches_example_store_baseline():
    records = [Example(r["question"], r["sql"]) for r in STORE]
    baseline = ExampleStore(records).top_examples("how many tickets by status", k=3)
    got = select_examples("lexical", STORE, "how many tickets by status", [], 3)
    assert [(g["question"], g["sql"]) for g in got] == [(e.question, e.sql) for e in baseline]


def test_no_overlap_gives_nothing_for_lexical():
    assert select_examples("lexical", STORE, "zebra giraffe", [], 3) == []


def test_k_zero_and_empty_store():
    assert select_examples("mmr", STORE, "tickets", [], 0) == []
    assert select_examples("hybrid", [], "tickets", [], 3) == []


def test_unknown_selector_rejected():
    with pytest.raises(ValueError):
        select_examples("random", STORE, "tickets", [], 1)


def test_tables_selector_prefers_overlap_over_wording():
    # "revenue" matches the payments example lexically, but the retrieved table is customers.
    got = select_examples("tables", STORE, "total revenue", ["customers", "invoices"], 1)
    assert "invoices" in got[0]["tables"] or "customers" in got[0]["tables"]


def test_mmr_covers_different_patterns():
    store = [
        rec("count tickets open", "SELECT 1 FROM t WHERE a = 1", ["t"], "count"),
        rec("count tickets closed", "SELECT 2 FROM t WHERE a = 2", ["t"], "count"),
        rec("count tickets pending", "SELECT 3 FROM t WHERE a = 3", ["t"], "count"),
        rec("count tickets grouped by status", "SELECT s FROM t GROUP BY s", ["t"], "group"),
    ]
    lexical = select_examples("lexical", store, "count tickets", [], 2)
    mmr = select_examples("mmr", store, "count tickets", [], 2)
    assert {r["pattern"] for r in lexical} == {"count"}
    assert len({r["pattern"] for r in mmr}) == 2


def test_shape_prefers_group_query_for_per_question():
    got = select_examples("shape", STORE, "tickets per status", [], 1)
    assert "GROUP BY" in got[0]["sql"]


def test_shape_prefers_anti_join_for_never_question():
    got = select_examples("shape", STORE, "customers who never paid", ["customers", "invoices"], 1)
    assert "NOT EXISTS" in got[0]["sql"]


def test_selectors_are_deterministic_and_return_store_records():
    for name in SELECTORS:
        a = select_examples(name, STORE, "count tickets by status", ["support_tickets"], 3)
        b = select_examples(
            name, list(reversed(STORE)), "count tickets by status", ["support_tickets"], 3
        )
        assert a == b
        assert all(r in STORE for r in a)
        assert len(a) <= 3


def test_duplicate_records_are_collapsed():
    dup = STORE + [dict(STORE[0])]
    got = select_examples("lexical", dup, "how many open tickets", [], 3)
    assert sum(1 for r in got if r["sql"] == STORE[0]["sql"]) == 1


def test_sql_shape_features():
    group = sql_shape("SELECT a, COUNT(*) FROM t JOIN u ON t.id = u.id GROUP BY a")
    assert group.joins == 1 and group.group and not group.anti
    anti = sql_shape("SELECT id FROM c WHERE id NOT IN (SELECT cid FROM i)")
    assert anti.anti
    left = sql_shape("SELECT c.id FROM c LEFT JOIN i ON i.cid = c.id WHERE i.id IS NULL")
    assert left.anti and left.joins == 1
    top = sql_shape("SELECT x FROM t ORDER BY x DESC LIMIT 3")
    assert top.topn
    ratio = sql_shape("SELECT a / b FROM t")
    assert ratio.ratio


def test_skeleton_ignores_literals():
    a = sql_shape("SELECT x FROM t WHERE status = 'open' LIMIT 5")
    b = sql_shape("SELECT x FROM t WHERE status = 'closed' LIMIT 10")
    assert a.skeleton == b.skeleton
    assert sql_shape("not sql at all ((").skeleton is None


def test_normalise_sql_is_case_and_space_insensitive():
    assert normalise_sql("SELECT  1 FROM t ;") == normalise_sql("select 1 from t")


def test_load_store_reads_flat_and_chat_rows(tmp_path):
    flat = tmp_path / "flat.jsonl"
    flat.write_text(
        json.dumps({"question": "q1", "sql": "SELECT 1 FROM t", "tables": ["t"]}) + "\n",
        encoding="utf-8",
    )
    chat = tmp_path / "chat.jsonl"
    user = "Schema...\n## Question\nhow many?"
    reply = json.dumps({"sql": "SELECT 2 FROM u", "assumptions": []})
    row = {
        "messages": [
            {"role": "user", "content": user},
            {"role": "assistant", "content": reply},
        ],
        "meta": {"pattern": "count", "template": "count|u", "tables": ["u"]},
    }
    chat.write_text(json.dumps(row) + "\n", encoding="utf-8")
    flat_recs = load_store(flat)
    chat_recs = load_store(chat)
    assert flat_recs[0]["question"] == "q1" and flat_recs[0]["pattern"] == ""
    assert chat_recs[0]["question"] == "how many?"
    assert chat_recs[0]["sql"] == "SELECT 2 FROM u"
    assert chat_recs[0]["tables"] == ["u"] and chat_recs[0]["template"] == "count|u"


def test_load_store_rejects_missing_keys(tmp_path):
    bad = tmp_path / "bad.jsonl"
    bad.write_text(json.dumps({"question": "q"}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_store(bad)
