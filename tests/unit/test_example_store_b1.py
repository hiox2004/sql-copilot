"""Few-shot example store for B1 (R1): exclusions, balance, determinism, and the built file.

Fakes and small fixtures for the rules; the built file data/training/examples_b1.jsonl is checked
for golden twins, PII and drop-in loading (no database, no model).
"""

import json
import sys
from collections import Counter
from pathlib import Path

import pytest
import sqlglot
from sqlglot import exp

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from training.data_gen import build_dataset as bd  # noqa: E402
from training.data_gen import build_example_store as S  # noqa: E402

from t2sql.core.config import REPO_ROOT  # noqa: E402
from t2sql.core.profile import load_profile  # noqa: E402
from t2sql.dialects import get_dialect  # noqa: E402
from t2sql.retrieval.dictionary import load_dictionary  # noqa: E402
from t2sql.retrieval.examples import ExampleStore, load_training_jsonl  # noqa: E402
from t2sql.validation.guard import guard_sql  # noqa: E402

OUT = REPO_ROOT / "data" / "training" / "examples_b1.jsonl"


@pytest.fixture(scope="module")
def env():
    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    dialect = get_dialect(profile.dialect)
    return {
        "dictionary": dictionary,
        "dialect": dialect,
        "sqlglot_name": dialect.sqlglot_name,
        "pii": sorted(dictionary.blocked_columns()),
        "ref_now": profile.ref_now,
    }


def _pool_row(i, sql, question=None, tables=("orders",), pattern="filtered_count"):
    return {
        "sql": sql,
        "tables": list(tables),
        "pattern": pattern,
        "template": f"t{i}|{tables[0]}",
        "question": question or f"Question number {i} about orders?",
    }


def _build(env, pool, verbal=(), conflicts=(), golden=()):
    return S.build(
        pool,
        list(verbal),
        list(conflicts),
        dictionary=env["dictionary"],
        dialect=env["dialect"],
        golden=list(golden),
        sqlglot_name=env["sqlglot_name"],
        ref_now=env["ref_now"],
    )


def _sample_pool():
    rows = []
    for i in range(30):
        rows.append(_pool_row(i, f"SELECT COUNT(*) AS n FROM orders WHERE total_cents > {i}"))
    for i in range(6):
        rows.append(
            _pool_row(
                100 + i,
                "SELECT o.id FROM orders o JOIN organizations c ON c.id = o.org_id "
                f"WHERE o.total_cents > {i}",
                question=f"Orders above {i} cents that have a customer?",
                tables=("orders", "organizations"),
                pattern="fk_join",
            )
        )
    return rows


def test_per_sql_cap_and_template_first(env):
    sql = "SELECT COUNT(*) AS cnt FROM orders WHERE total_cents > 7"
    pool = [
        _pool_row(1, sql, question="First template question?"),
        *[
            _pool_row(
                10 + k,
                f"SELECT o.id FROM orders o JOIN organizations c ON c.id = o.org_id "
                f"WHERE o.total_cents = {k}",
                tables=("orders", "organizations"),
                pattern="fk_join",
            )
            for k in range(3)  # joins are never cut, and singles may be 2/3 of them
        ],
    ]
    verbal = [
        {
            "sql": sql,
            "tables": ["orders"],
            "pattern": "filtered_count",
            "template": "t1|orders",
            "template_question": "First template question?",
            "candidates": [
                {"question": "Paraphrase one about orders over seven?"},
                {"question": "Paraphrase two about orders over seven?"},
            ],
        }
    ]
    rows, _ = _build(env, pool, verbal)
    mine = [r for r in rows if r["meta"]["template"] == "t1|orders"]
    assert sorted(r["meta"]["source"] for r in mine) == ["paraphrase", "template"]


def test_store_rows_have_meta_and_load(env, tmp_path):
    rows, _ = _build(env, _sample_pool())
    path = tmp_path / "store.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    for r in rows:
        assert set(r["meta"]) >= {"tables", "pattern", "template", "source"}
        assert r["meta"]["source"] in {"template", "paraphrase"}
        assert r["messages"][-1]["role"] == "assistant"
    examples = load_training_jsonl(path)
    assert len(ExampleStore(examples)) == len(rows)


def test_golden_twin_is_dropped(env):
    sql = "SELECT COUNT(*) AS cnt FROM orders WHERE total_cents > 7"
    golden = [("gold_x", bd.norm_sql(sql, env["sqlglot_name"]))]
    rows, stats = _build(env, [_pool_row(1, sql)], golden=golden)
    assert rows == []
    assert stats["filter_drops"]["golden_twin:template"] == 1


def test_conflict_sql_is_dropped(env):
    sql = "SELECT COUNT(*) AS cnt FROM orders WHERE total_cents > 7"
    conflicts = [{"sql": sql, "question": "anything"}]
    rows, stats = _build(env, [_pool_row(1, sql)], conflicts=conflicts)
    assert rows == []
    assert stats["filter_drops"]["definition_conflict:template"] == 1


def test_pii_column_is_dropped(env):
    table, column = env["pii"][0]
    sql = f"SELECT {column} FROM {table} LIMIT 5"
    rows, stats = _build(env, [_pool_row(1, sql, tables=(table,))])
    assert rows == []
    assert stats["filter_drops"].get("pii:template") == 1


def test_guard_refusal_is_dropped(env):
    sql = "DELETE FROM orders WHERE total_cents > 7"
    rows, stats = _build(env, [_pool_row(1, sql)])
    assert rows == []
    assert any(k.startswith("guard:") for k in stats["filter_drops"])


def test_paraphrase_gate_drops_bad_value(env):
    sql = "SELECT COUNT(*) AS cnt FROM orders WHERE status = 'refunded'"
    verbal = [
        {
            "sql": sql,
            "tables": ["orders"],
            "pattern": "filtered_count",
            "template": "t9|orders",
            "template_question": "How many refunded orders?",
            "candidates": [{"question": "How many orders were cancelled?"}],
        }
    ]
    kept, drops = S.paraphrase_cands(verbal)
    assert kept == []
    assert sum(drops.values()) == 1


def test_balance_caps_singles_and_keeps_joins():
    singles = [
        S.Cand(
            f"q{i}",
            f"SELECT COUNT(*) AS c FROM orders WHERE total_cents > {i}",
            ("orders",),
            "p",
            f"t{i}",
            "template",
            f"q{i}",
        )
        for i in range(20)
    ]
    joins = [
        S.Cand(
            f"j{i}",
            f"SELECT o.id FROM orders o JOIN organizations c ON c.id = o.org_id "
            f"WHERE o.total_cents > {i}",
            ("orders", "organizations"),
            "p",
            f"j{i}",
            "template",
            f"j{i}",
        )
        for i in range(5)
    ]
    final, _ = S.balance(singles + joins, None)
    buckets = Counter(bd.shape_bucket(c.sql, None) for c in final)
    assert buckets["join1"] == 5  # joins all kept
    assert buckets["single"] <= int(5 * S.SINGLE_MAX_SHARE / (1 - S.SINGLE_MAX_SHARE))


def test_build_is_deterministic(env):
    pool = _sample_pool()
    a, _ = _build(env, pool)
    b, _ = _build(env, list(reversed(pool)))
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_built_file_has_no_golden_twin():
    if not OUT.exists():
        pytest.skip("run python -m training.data_gen.build_example_store first")
    sqlglot_name = bd.profile_sqlglot_name()
    golden = bd.golden_norms(sqlglot_name)
    for row in _read(OUT):
        sql = row["messages"][-1]["content"]
        sql = json.loads(sql)["sql"]
        assert bd.golden_twin(bd.norm_sql(sql, sqlglot_name), golden) is None, sql


def test_built_file_has_no_pii_and_passes_guard():
    if not OUT.exists():
        pytest.skip("run python -m training.data_gen.build_example_store first")
    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    dialect = get_dialect(profile.dialect)
    blocked = dictionary.blocked_columns()
    for row in _read(OUT):
        sql = json.loads(row["messages"][-1]["content"])["sql"]
        guard_sql(
            sql, dialect=dialect, allowed_tables=set(dictionary.tables), blocked_columns=blocked
        )
        pii_names = {c for t, c in blocked if t in row["meta"]["tables"]}
        tree = sqlglot.parse_one(sql, read=dialect.sqlglot_name)
        used = {c.name.lower() for c in tree.find_all(exp.Column)}
        assert not (used & pii_names), sql


def test_built_file_loads_and_meta_complete():
    if not OUT.exists():
        pytest.skip("run python -m training.data_gen.build_example_store first")
    examples = load_training_jsonl(OUT)
    assert len(ExampleStore(examples)) == len(examples) > 0
    for row in _read(OUT):
        assert set(row["meta"]) >= {"tables", "pattern", "template", "source"}


def _read(path):
    return [
        json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line
    ]
