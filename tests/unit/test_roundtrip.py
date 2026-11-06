"""Round-trip check: scoring, distractors, filter tagging and summaries (fake chat and executor)."""

import json

import pytest
from training.data_gen.roundtrip import (
    ERROR,
    FAIL,
    PASS,
    Case,
    evaluate_candidate,
    gold_result,
    pick_candidates,
    pick_distractors,
    roundtrip_filter,
    sample_sqls,
    summarize,
)

from t2sql.generation.client import ModelServerError
from t2sql.validation.guard import GuardViolation

GOLD_SQL = "SELECT COUNT(*) AS n FROM api_keys"
CASE = Case(GOLD_SQL, "How many API keys are there?", "formal", "count")
MESSAGES = [{"role": "user", "content": "x"}]


def reply(sql: str) -> str:
    return json.dumps({"sql": sql, "assumptions": []})


def fake_ask(text):
    return lambda messages: text


def fake_run(table):
    """Executor fake: a dict of sql -> rows; a value that is an Exception is raised."""

    def run(sql):
        value = table[sql]
        if isinstance(value, Exception):
            raise value
        return value

    return run


def test_pass_when_rows_match_gold():
    run = fake_run({GOLD_SQL: [(4,)], "SELECT 4 AS n": [(4,)]})
    rec = evaluate_candidate(CASE, MESSAGES, fake_ask(reply("SELECT 4 AS n")), run, [(4,)], None)
    assert rec["status"] == PASS
    assert rec["model_sql"] == "SELECT 4 AS n"


def test_row_order_does_not_matter_without_order_by():
    run = fake_run({"SELECT 2 UNION SELECT 1": [(2,), (1,)]})
    rec = evaluate_candidate(
        CASE, MESSAGES, fake_ask(reply("SELECT 2 UNION SELECT 1")), run, [(1,), (2,)], None
    )
    assert rec["status"] == PASS


def test_fail_when_rows_differ():
    run = fake_run({"SELECT 5": [(5,)]})
    rec = evaluate_candidate(CASE, MESSAGES, fake_ask(reply("SELECT 5")), run, [(4,)], None)
    assert rec["status"] == FAIL
    assert rec["reason"] == "rows differ"


def test_guard_refusal_is_a_fail_with_reason():
    run = fake_run({"DELETE FROM api_keys": GuardViolation("single_select", "not a SELECT")})
    rec = evaluate_candidate(
        CASE, MESSAGES, fake_ask(reply("DELETE FROM api_keys")), run, [(4,)], None
    )
    assert rec["status"] == FAIL
    assert "GuardViolation" in rec["reason"]


def test_unparseable_reply_is_a_fail():
    rec = evaluate_candidate(CASE, MESSAGES, fake_ask("not json"), fake_run({}), [(4,)], None)
    assert rec["status"] == FAIL
    assert rec["reason"] == "unparseable reply"
    assert rec["model_sql"] is None


def test_server_error_is_recorded_as_fail():
    def down(messages):
        raise ModelServerError("connection refused")

    rec = evaluate_candidate(CASE, MESSAGES, down, fake_run({}), [(4,)], None)
    assert rec["status"] == FAIL
    assert rec["reason"].startswith("model server")


def test_gold_error_is_error_and_model_is_not_called():
    calls = []

    def ask(messages):
        calls.append(messages)
        return reply("SELECT 1")

    rec = evaluate_candidate(CASE, MESSAGES, ask, fake_run({}), None, "broken gold")
    assert rec["status"] == ERROR
    assert rec["reason"] == "gold: broken gold"
    assert calls == []


def test_gold_result_captures_gold_errors():
    rows, err = gold_result("SELECT x", fake_run({"SELECT x": RuntimeError("no column")}))
    assert rows is None and "no column" in err
    rows, err = gold_result("SELECT 1", fake_run({"SELECT 1": [(1,)]}))
    assert rows == [(1,)] and err is None


def test_order_by_in_gold_makes_order_matter():
    sql = "SELECT a FROM t ORDER BY a"
    case = Case(sql, "q", "formal", "p")
    run = fake_run({"SELECT a FROM t ORDER BY a DESC": [(2,), (1,)]})
    rec = evaluate_candidate(
        case, MESSAGES, fake_ask(reply("SELECT a FROM t ORDER BY a DESC")), run, [(1,), (2,)], None
    )
    assert rec["status"] == FAIL


def test_distractors_are_non_gold_and_bounded():
    gold = ["api_keys"]
    all_tables = ["api_keys", "campaigns", "leads", "invoices", "users"]
    for key in ("a", "b", "c", "d"):
        picked = pick_distractors(gold, ["api_keys", "leads"], all_tables, key)
        assert 1 <= len(picked) <= 2
        assert "api_keys" not in picked
        assert len(set(picked)) == len(picked)


def test_distractors_are_deterministic():
    args = (["api_keys"], ["leads", "campaigns"], ["api_keys", "leads", "campaigns"], "k")
    assert pick_distractors(*args) == pick_distractors(*args)


def test_distractors_fill_from_rest_when_ranking_is_short():
    picked = pick_distractors(["a"], [], ["a", "b", "c"], "x")
    assert picked and set(picked) <= {"b", "c"}


def test_sample_is_seeded_and_skips_rows_without_candidates():
    rows = [
        {"sql": f"SELECT {i}", "candidates": [{"question": "q", "style": "s"}]} for i in range(10)
    ]
    rows.append({"sql": "SELECT none", "candidates": []})
    first = sample_sqls(rows, 4, seed=0)
    assert first == sample_sqls(rows, 4, seed=0)
    assert len(first) == 4
    assert all(r["candidates"] for r in first)


def test_pick_candidates_limits_per_sql():
    row = {"sql": "SELECT 1", "candidates": [{"question": str(i), "style": "s"} for i in range(4)]}
    picked = pick_candidates(row, 2, seed=0)
    assert len(picked) == 2 and len({c["question"] for c in picked}) == 2


def test_filter_tags_without_deleting():
    rows = [
        {
            "sql": "SELECT 1",
            "tables": ["t"],
            "pattern": "count",
            "candidates": [
                {"style": "formal", "question": "ok q"},
                {"style": "colloquial", "question": "bad q"},
                {"style": "imperative", "question": "gold broke"},
                {"style": "concise", "question": "not run"},
            ],
        }
    ]
    report = [
        {"sql": "SELECT 1", "question": "ok q", "status": PASS},
        {"sql": "SELECT 1", "question": "bad q", "status": FAIL},
        {"sql": "SELECT 1", "question": "gold broke", "status": ERROR},
    ]
    out = roundtrip_filter(rows, report)
    tags = [c["rt"] for c in out[0]["candidates"]]
    assert tags == ["pass", "fail", "untested", "untested"]
    assert len(out[0]["candidates"]) == 4  # nothing deleted
    assert "rt" not in rows[0]["candidates"][0]  # input not mutated


def test_summary_excludes_gold_errors_from_rate():
    report = [
        {"status": PASS, "style": "formal", "pattern": "count"},
        {"status": FAIL, "style": "formal", "pattern": "count"},
        {"status": FAIL, "style": "colloquial", "pattern": "join"},
        {"status": ERROR, "style": "colloquial", "pattern": "join"},
    ]
    s = summarize(report)
    assert s["overall"]["pass_rate"] == pytest.approx(1 / 3, abs=1e-3)
    assert s["overall"]["error"] == 1
    assert s["by_style"]["formal"]["pass_rate"] == 0.5
    assert s["by_pattern"]["join"]["pass"] == 0
