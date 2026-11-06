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
