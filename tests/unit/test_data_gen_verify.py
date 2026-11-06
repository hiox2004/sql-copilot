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
            return [(next(counter) + 1,)]  # never 0: zero would be degenerate_zero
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


def test_single_zero_row_is_degenerate():
    v = Verifier(lambda sql: [(0,)])
    assert v.check(cand("how many x", "SELECT COUNT(*) FROM a")) == "degenerate_zero"
    v = Verifier(lambda sql: [(0, None)])
    assert v.check(cand("how many x", "SELECT COUNT(*) FROM a")) == "degenerate_zero"


def test_nonzero_or_multi_row_is_not_degenerate():
    assert Verifier(lambda sql: [(3,)]).check(cand("how many x", "SELECT 3")) is None
    assert Verifier(lambda sql: [(0,), (0,)]).check(cand("how many x", "SELECT 0")) is None


def test_all_null_result_is_empty():
    v = Verifier(lambda sql: [(None,)])
    assert v.check(cand("q seven eight", "SELECT sum(x) FROM a")) == "empty_result"


def _ok(sql):
    return [(1,)]


def _lit_cands(values, pattern="enum"):
    return [
        cand(f"list rows with status {i}", f"SELECT id FROM t WHERE s = '{v}'", pattern)
        for i, v in enumerate(values)
    ]


def test_cap_default_is_one_and_matches_explicit_one():
    cands = _lit_cands(["a", "b", "c"]) + [cand("count all t", "SELECT count(*) FROM t")]
    default = Verifier(_ok)
    explicit = Verifier(_ok, shape_cap=1)
    kept_default = [c.sql for c in default.filter(cands)]
    kept_explicit = [c.sql for c in explicit.filter(cands)]
    assert (
        kept_default
        == kept_explicit
        == ["SELECT id FROM t WHERE s = 'a'", "SELECT count(*) FROM t"]
    )
    assert default.rejected == explicit.rejected
    assert default.rejected["duplicate_shape"] == 2
    assert "shape_cap" not in default.rejected


def test_cap_three_keeps_three_distinct_literal_variants_and_drops_repeats():
    v = Verifier(_ok, shape_cap=3)
    kept = v.filter(_lit_cands(["a", "a", "b", "c", "c", "d"]))
    assert [c.sql for c in kept] == [
        "SELECT id FROM t WHERE s = 'a'",
        "SELECT id FROM t WHERE s = 'b'",
        "SELECT id FROM t WHERE s = 'c'",
    ]
    assert v.rejected["duplicate_sql"] == 2  # the repeated 'a' and 'c' are identical SQL
    assert v.rejected["shape_cap"] == 1  # 'd' is a new literal but over the cap
    assert v.distinct_string_literals == 3


def test_identical_sql_does_not_use_up_cap_slots():
    v = Verifier(_ok, shape_cap=2)
    kept = v.filter(_lit_cands(["a", "a", "a", "b"]))
    assert [c.sql for c in kept] == [
        "SELECT id FROM t WHERE s = 'a'",
        "SELECT id FROM t WHERE s = 'b'",
    ]
    assert v.rejected["duplicate_sql"] == 2


def test_coverage_prefers_unused_literal_over_repeat_in_one_call():
    # sql order would keep 'a' twice; coverage keeps 'a' then 'z'
    v = Verifier(_ok, shape_cap=2)
    kept = v.filter(_lit_cands(["a", "a", "z"]))
    assert [c.sql for c in kept] == [
        "SELECT id FROM t WHERE s = 'a'",
        "SELECT id FROM t WHERE s = 'z'",
    ]


def test_coverage_counts_literals_already_kept_in_earlier_calls():
    v = Verifier(_ok, shape_cap=2)
    assert len(v.filter(_lit_cands(["a"]))) == 1
    kept = v.filter(_lit_cands(["a", "b"]))  # room for one more; 'b' is the new value
    assert [c.sql for c in kept] == ["SELECT id FROM t WHERE s = 'b'"]
    assert v.rejected["shape_cap"] == 1


def test_cap_selection_is_deterministic_regardless_of_input_order():
    cands = _lit_cands(["d", "a", "c", "b", "e"])
    first = sorted(c.sql for c in Verifier(_ok, shape_cap=3).filter(list(cands)))
    second = sorted(c.sql for c in Verifier(_ok, shape_cap=3).filter(list(reversed(cands))))
    assert first == second
    assert first == [
        "SELECT id FROM t WHERE s = 'a'",
        "SELECT id FROM t WHERE s = 'b'",
        "SELECT id FROM t WHERE s = 'c'",
    ]


def test_golden_shape_stays_blocked_whatever_the_cap():
    golden = sql_shape("SELECT id FROM t WHERE s = 'x'")
    v = Verifier(_ok, {golden}, [], shape_cap=3)
    kept = v.filter(_lit_cands(["p", "q", "r"]))
    assert kept == []
    assert v.rejected["golden_shape_leak"] == 3
    assert v.rejected["shape_cap"] == 0


def test_numeric_literals_in_where_count_for_coverage():
    v = Verifier(_ok, shape_cap=2)
    first = v.filter([cand("orders over ten", "SELECT id FROM o WHERE total > 10")])
    assert len(first) == 1
    # 10 is already used for this shape, so the 50 variant wins the single free slot
    kept = v.filter(
        [
            cand("orders over ten again", "SELECT id FROM o WHERE total > 10"),
            cand("orders over fifty", "SELECT id FROM o WHERE total > 50"),
        ]
    )
    assert [c.sql for c in kept] == ["SELECT id FROM o WHERE total > 50"]
    assert v.distinct_string_literals == 0


def test_cap_must_be_positive():
    import pytest

    with pytest.raises(ValueError):
        Verifier(_ok, shape_cap=0)
