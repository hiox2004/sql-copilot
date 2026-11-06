import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # `training/` is not installed

from training.data_gen.build_dataset import to_record  # noqa: E402
from training.data_gen.verify import Verifier, sql_shape  # noqa: E402


def cand(q, sql, pattern="p"):
    return SimpleNamespace(question=q, sql=sql, pattern=pattern, tables=["t"])


def test_shape_ignores_literals_aliases_case():
    a = sql_shape("SELECT id AS x FROM users u WHERE age > 5")
    b = sql_shape("select id from users where age > 99")
    assert a == b


def test_rejection_reasons():
    counter = iter(range(1000))

    def run(sql):
        if sql == "SELECT 2 FROM b":
            return []
        if sql == "SELECT 3 FROM c":
            return [(1,)] * 101
        if sql == "SELECT 4 FROM d":
            return [(next(counter),)]
        return [(1,)]

    v = Verifier(run)
    kept = v.filter(
        [
            cand("how many a", "SELECT 1 FROM a"),
            cand("show b rows please", "SELECT 2 FROM b"),
            cand("show all c things", "SELECT 3 FROM c"),
            cand("what about d now", "SELECT 4 FROM d"),
            cand("totally other e", "SELECT x FROM"),
            cand("how many a again", "SELECT 1 FROM a WHERE 1 = 1"),
            cand("dup of first shape", "select 1 from a"),
        ]
    )
    assert [c.sql for c in kept] == ["SELECT 1 FROM a", "SELECT 1 FROM a WHERE 1 = 1"]
    for reason in (
        "empty_result",
        "too_many_rows",
        "not_deterministic",
        "unparsable",
        "duplicate_shape",
    ):
        assert v.rejected[reason] == 1


def test_error_is_rejected():
    def boom(sql):
        raise RuntimeError("guard")

    v = Verifier(boom)
    assert v.filter([cand("q one two", "SELECT 1")]) == []
    assert v.rejected["guard_or_db_error"] == 1


def test_golden_leakage():
    shape = sql_shape("SELECT a FROM t WHERE b = 1")
    v = Verifier(lambda s: [(1,)], {shape}, ["how many customers are active right now"])
    kept = v.filter(
        [
            cand("something novel here", "SELECT a FROM t WHERE b = 7"),
            cand("how many customers are active right now?", "SELECT z FROM t"),
            cand("list all invoices over limit", "SELECT i FROM invoices"),
        ]
    )
    assert [c.sql for c in kept] == ["SELECT i FROM invoices"]
    assert v.rejected["golden_shape_leak"] == 1
    assert v.rejected["golden_question_leak"] == 1


def test_record_uses_prompt_builder():
    rec = to_record(cand("q?", "SELECT 1"), "CTX", datetime(2026, 11, 5, 12, tzinfo=UTC))
    assert [m["role"] for m in rec["messages"]] == ["system", "user", "assistant"]
    user = rec["messages"][1]["content"]
    assert "CTX" in user and "q?" in user
    assert json.loads(rec["messages"][2]["content"]) == {"sql": "SELECT 1", "assumptions": []}


def test_shape_ignores_renamed_table_and_select_aliases():
    a = sql_shape("SELECT o.id, count(*) AS n FROM orders o GROUP BY o.id ORDER BY n")
    b = sql_shape("SELECT x.id, count(*) AS total FROM orders x GROUP BY x.id ORDER BY total")
    assert a == b


def test_shape_still_separates_different_tables_and_in_lists_collapse():
    assert sql_shape("SELECT a.id FROM t1 a") != sql_shape("SELECT a.id FROM t2 a")
    assert sql_shape("SELECT 1 FROM t WHERE x IN (1,2)") == sql_shape(
        "SELECT 1 FROM t WHERE x IN (1,2,3)"
    )


def test_row_order_alone_is_not_nondeterminism_but_limit_without_order_is():
    runs = iter([[(1,), (2,)], [(2,), (1,)]])
    v = Verifier(lambda sql: next(runs))
    assert v.check(cand("q one two three", "SELECT id FROM a ORDER BY id")) is None
    v2 = Verifier(lambda sql: [(1,)])
    assert v2.check(cand("q four five six", "SELECT id FROM a LIMIT 5")) == "not_deterministic"


def test_all_null_result_is_empty():
    v = Verifier(lambda sql: [(None,)])
    assert v.check(cand("q seven eight", "SELECT sum(x) FROM a")) == "empty_result"
