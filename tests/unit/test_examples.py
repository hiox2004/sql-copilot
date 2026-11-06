import json

import pytest

from t2sql.retrieval.examples import (
    Example,
    ExampleStore,
    examples_for_eval,
    load_training_jsonl,
)
from t2sql.validation.golden import GoldenItem
from t2sql.validation.splits import split_of

RECS = [
    Example("How many open tickets are there?", "SELECT 1 FROM support_tickets"),
    Example("Total revenue this month", "SELECT 2 FROM payments"),
    Example("Count tickets by status", "SELECT 3 FROM support_tickets"),
    Example("List plans", "SELECT 4 FROM plans"),
]


def test_ranking_prefers_similar_question():
    top = ExampleStore(RECS).top_examples("how many open tickets", k=2)
    assert top[0].sql == "SELECT 1 FROM support_tickets"
    assert len(top) == 2


def test_no_overlap_returns_nothing():
    assert ExampleStore(RECS).top_examples("zebra giraffe") == []


def test_deterministic_ties_and_input_order_independent():
    a = Example("count tickets", "SELECT b")
    b = Example("count tickets", "SELECT a")
    r1 = ExampleStore([a, b]).top_examples("count tickets", k=2)
    r2 = ExampleStore([b, a]).top_examples("count tickets", k=2)
    assert r1 == r2
    assert [e.sql for e in r1] == ["SELECT a", "SELECT b"]


def test_exclude_templates():
    # no template in the dev/test hash space is needed: find one on the "train" side is
    # impossible (split_of is dev/test only), so exclusion is tested on template=None + name
    store = ExampleStore([Example("count tickets", "S1"), Example("count tickets x", "S2")])
    assert [e.sql for e in store.top_examples("count tickets", exclude_templates=["zz"])] == [
        "S1",
        "S2",
    ]


def test_golden_split_template_rejected():
    assert split_of("commerce_01") in ("dev", "test")
    with pytest.raises(ValueError):
        ExampleStore([Example("q q q", "s", template="commerce_01")])


def _gold(q, sql):
    return GoldenItem(id="g1", template="g1", question=q, sql=sql, difficulty="easy")


def test_examples_for_eval_removes_leaks():
    base = ExampleStore(RECS)
    gold = [
        _gold("how many OPEN tickets are there", "select 9"),
        _gold("Other question here", "SELECT 4 FROM plans;"),
    ]
    store = examples_for_eval("dev", base, gold)
    sqls = {e.sql for e in store.examples}
    assert "SELECT 1 FROM support_tickets" not in sqls  # same question modulo case and "?"
    assert "SELECT 4 FROM plans" not in sqls  # same SQL modulo case and ";"
    assert len(store) == 2
    with pytest.raises(ValueError):
        examples_for_eval("train", base, gold)


def test_load_training_jsonl(tmp_path):
    row = {
        "messages": [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "## Tables\nx\n\n## Question\nCount users?"},
            {"role": "assistant", "content": json.dumps({"sql": "SELECT 1", "assumptions": []})},
        ]
    }
    p = tmp_path / "t.jsonl"
    p.write_text(json.dumps(row) + "\n", encoding="utf-8")
    assert load_training_jsonl(p) == [Example("Count users?", "SELECT 1")]
