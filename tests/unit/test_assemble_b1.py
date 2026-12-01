"""Arm B1 assembly and the preflight gates, with small fakes (no database, no model)."""

import hashlib
import importlib.util
import json
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from training.data_gen import build_dataset as bd  # noqa: E402

REF_NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def dialect():
    return bd.profile_sqlglot_name()


@pytest.fixture(scope="module")
def dictionary():
    from t2sql.core.config import REPO_ROOT
    from t2sql.retrieval.dictionary import load_dictionary

    return load_dictionary(REPO_ROOT / "data" / "dictionaries" / "saas.yaml")


def _pool(n_single=60, n_join1=30, n_join2=12, n_nojoin=12):
    rows = []
    for i in range(n_single):
        alias = "n" if i % 2 == 0 else "cnt"
        rows.append(
            {
                "sql": f"SELECT COUNT(*) AS {alias} FROM orders WHERE amount_{i} > {i}",
                "tables": ["orders"],
                "pattern": "filtered_count",
                "template": f"s{i}",
                "question": f"How many orders are above {i} cents?",
            }
        )
    for i in range(n_join1):
        rows.append(
            {
                "sql": (
                    "SELECT o.id FROM orders o JOIN customers c ON c.id = o.customer_id "
                    f"WHERE o.amount_{i} > {i}"
                ),
                "tables": ["orders", "customers"],
                "pattern": "fk_join",
                "template": f"j{i}",
                "question": f"Which orders over {i} cents belong to a customer?",
            }
        )
    for i in range(n_join2):
        rows.append(
            {
                "sql": (
                    "SELECT o.id FROM orders o JOIN customers c ON c.id = o.customer_id "
                    "JOIN plans p ON p.id = c.plan_id "
                    f"WHERE p.price_{i} > {i}"
                ),
                "tables": ["orders", "customers", "plans"],
                "pattern": "two_hop_join",
                "template": f"k{i}",
                "question": f"Orders of customers on plans priced above {i} cents",
            }
        )
    for i in range(n_nojoin):
        rows.append(
            {
                "sql": (
                    "SELECT id FROM orders WHERE customer_id IN "
                    f"(SELECT id FROM customers WHERE seats_{i} > {i})"
                ),
                "tables": ["orders", "customers"],
                "pattern": "subquery",
                "template": f"m{i}",
                "question": f"Orders from customers with more than {i} seats",
            }
        )
    return rows


def _context_for(rec):
    return "CTX"


def _shuffle(rows, fraction):
    out = []
    for i, row in enumerate(rows):
        if i % 3 == 0:  # a deterministic "copy" with the same SQL, as augment_rows does
            copy = json.loads(json.dumps(row))
            copy["meta"] = dict(row["meta"])
            out.append(copy)
    return out


def test_shape_bucket_and_idiom(dialect):
    single = "SELECT COUNT(*) AS n FROM orders WHERE x IS NOT NULL"
    assert bd.shape_bucket(single, dialect) == "single"
    assert bd.shape_bucket("SELECT a FROM t1 JOIN t2 ON t1.id = t2.id", dialect) == "join1"
    assert bd.shape_bucket("SELECT a FROM t1 JOIN t2 ON 1=1 JOIN t3 ON 1=1", dialect) == "join2"
    nojoin = "SELECT a FROM t1 WHERE b IN (SELECT b FROM t2)"
    assert bd.shape_bucket(nojoin, dialect) == "multi_nojoin"
    assert bd.is_idiom(single, dialect)
    assert bd.is_idiom("SELECT x, COUNT(*) FROM t GROUP BY x ORDER BY n DESC", dialect)
    assert bd.is_idiom("SELECT id FROM t ORDER BY n DESC", dialect)
    assert not bd.is_idiom("SELECT COUNT(*) AS total FROM t", dialect)


def test_golden_twin_uses_difflib_ratio(dialect):
    golden = [("g1", bd.norm_sql("SELECT id FROM orders WHERE amount_cents > 100", dialect))]
    same = bd.norm_sql("SELECT id FROM orders WHERE amount_cents > 100", dialect)
    near = bd.norm_sql("SELECT id FROM orders WHERE amount_cents > 300", dialect)
    far = bd.norm_sql("SELECT name FROM customers GROUP BY name", dialect)
    assert bd.golden_twin(same, golden) == "g1"
    assert bd.golden_twin(near, golden) == "g1"
    assert bd.golden_twin(far, golden) is None


def test_select_caps_per_sql_template_kind_and_idiom(dialect):
    def cand(i, bucket="single", kind="template", idiom=False, sql=None, tmpl_cap=None):
        sql = sql or f"SELECT {i} FROM t{i}"
        return {
            "rec": {"id": i},
            "bucket": bucket,
            "kind": kind,
            "template": f"tm{i}",
            "tmpl_cap": tmpl_cap,
            "sql_key": sql,
            "origin_key": sql,
            "idiom": idiom,
            "skeleton": sql,
        }

    same = [cand(i, sql="SELECT 1 FROM same") for i in range(10)]
    idioms = [cand(100 + i, idiom=True) for i in range(40)]
    plain = [cand(200 + i) for i in range(40)]
    capped = [cand(300 + i, tmpl_cap=1) for i in range(5)]
    for c in capped:
        c["template"] = "one_template"
    chosen = bd._select_b1(same + idioms + plain + capped, {"single": 40}, seed=0)["single"]
    assert sum(1 for c in chosen if c["sql_key"] == "SELECT 1 FROM same") <= bd.B1_MAX_PER_SQL
    assert sum(1 for c in chosen if c["idiom"]) <= int(bd.B1_IDIOM_SHARE * 40)
    assert sum(1 for c in chosen if c["template"] == "one_template") <= 1
    assert len(chosen) == 40


def test_assemble_b1_meets_caps_and_drops_twins(dialect, dictionary):
    pool = _pool()
    twin_sql = "SELECT name FROM plans ORDER BY name"
    pool.append(
        {
            "sql": twin_sql,
            "tables": ["plans"],
            "pattern": "list",
            "template": "twin",
            "question": "List the plan names.",
        }
    )
    golden = [("commerce_04", bd.norm_sql(twin_sql, dialect))]
    gate_calls = []

    def gate_reject(question, sql, template_question=None):
        gate_calls.append(question)
        return "window:amount_mismatch" if "above 7 cents" in question else None

    verbalized = [
        {
            "sql": pool[0]["sql"],
            "tables": ["orders"],
            "pattern": "filtered_count",
            "template": "s0",
            "template_question": "How many orders?",
            "candidates": [
                {"question": "How many orders are above 7 cents?", "style": "imperative"},
                {"question": "Count the orders over 7 cents.", "style": "imperative"},
            ],
        }
    ]
    files, stats = bd.assemble_b1(
        pool,
        verbalized,
        [],
        context_for=_context_for,
        shuffle_fn=_shuffle,
        dictionary=dictionary,
        ref_now=REF_NOW,
        golden=golden,
        sqlglot_name=dialect,
        gate_reject=gate_reject,
        definition_reject=None,
        target_rows=200,
        seed=0,
    )
    train = files["train"]
    assert train, "B1 must produce train rows"
    sqls = Counter(bd.norm_sql(bd._sql_of(r), dialect) for r in train)
    assert max(sqls.values()) <= bd.B1_MAX_PER_SQL
    assert all(bd.norm_sql(bd._sql_of(r), dialect) != golden[0][1] for r in train)
    assert stats["golden_twin_hits"].get("commerce_04", 0) >= 1
    assert stats["size_N"] > 0
    skeletons = Counter(bd.b1_skeleton(bd._sql_of(r), dialect) for r in train)
    assert max(skeletons.values()) <= bd.B1_SKELETON_CAP
    buckets = Counter(bd.shape_bucket(bd._sql_of(r), dialect) for r in train)
    n = len(train)
    assert (buckets["join1"] + buckets["join2"]) / n <= 0.37 + 1e-9
    assert buckets["single"] / n <= 0.55 + 1e-9
    idiom = sum(bd.is_idiom(bd._sql_of(r), dialect) for r in train)
    assert idiom / n <= bd.B1_IDIOM_SHARE
    val_t = {r["meta"]["template"] for r in files["val"]}
    assert not val_t & {r["meta"]["template"] for r in train}
    assert "How many orders are above 7 cents?" in gate_calls  # gate ran on paraphrases
    assert any(k.startswith("window") for k in stats["dropped"])


def test_gate_verbalized_drops_only_failing_candidates():
    rows = [
        {
            "sql": "SELECT 1",
            "template_question": "q",
            "candidates": [{"question": "bad one"}, {"question": "good one"}],
        }
    ]

    def gate(question, sql, template_question=None):
        return "value:x" if question == "bad one" else None

    out, drops = bd._gate_verbalized(rows, gate)
    assert [c["question"] for c in out[0]["candidates"]] == ["good one"]
    assert drops == Counter({"value:x": 1})


# ---------------------------------------------------------------- preflight (fakes, no DB)


def _load_preflight():
    spec = importlib.util.spec_from_file_location(
        "preflight_under_test", REPO / "scripts" / "audit" / "preflight.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _chat(sql, template, question="How many things?"):
    return {
        "messages": [
            {"role": "system", "content": "s"},
            {"role": "user", "content": f"ctx\n\n## Question\n{question}"},
            {"role": "assistant", "content": json.dumps({"sql": sql, "assumptions": []})},
        ],
        "meta": {"template": template, "kind": "template", "pattern": "p", "tables": []},
    }


def _write_arm(arm_dir, train, val, val_para=(), devlike=()):
    arm_dir.mkdir(parents=True, exist_ok=True)
    files = {"train": train, "val": val, "val_paraphrase": list(val_para)}
    manifest = {"files": {}}
    for name, rows in files.items():
        path = arm_dir / f"{name}.jsonl"
        text = "".join(json.dumps(r) + "\n" for r in rows)
        path.write_text(text, encoding="utf-8")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest["files"][name] = {"rows": len(rows), "sha256": digest}
    (arm_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (arm_dir / "val_devlike.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in devlike), encoding="utf-8"
    )


def test_preflight_reports_fail_on_bad_arm(tmp_path, dialect):
    pf = _load_preflight()
    train = [_chat(f"SELECT COUNT(*) AS n FROM t WHERE a > {i}", f"t{i}") for i in range(4)]
    val = [_chat("SELECT 1 FROM t", "tv", "Another?")]
    arm = tmp_path / "B1"
    _write_arm(arm, train, val)
    gates = pf.check_arm(
        arm,
        golden=[SimpleNamespace(id="g1", sql="SELECT a FROM z WHERE q = 9")],
        sqlglot_name=dialect,
        min_rows=1,
        definition_checks=[lambda q, s: []],
    )
    by_name = {g.name: g for g in gates}
    assert by_name["manifest present, file hashes match"].ok
    assert not by_name["join share (1+ join)"].ok  # no joins at all
    assert by_name["rows per distinct SQL <= max"].ok  # four distinct SQL strings
    assert not by_name["val_devlike present and dev-only"].ok  # devlike missing
    assert by_name["val is template-disjoint from train"].ok
    assert by_name["golden twins = 0 (train, val, val_paraphrase)"].ok


def test_preflight_detects_template_overlap_and_hash_mismatch(tmp_path, dialect):
    pf = _load_preflight()
    train = [_chat("SELECT COUNT(*) AS cnt FROM t", "same")]
    val = [_chat("SELECT COUNT(*) AS cnt FROM u", "same")]
    arm = tmp_path / "B1"
    _write_arm(arm, train, val)
    gates = pf.check_arm(
        arm,
        golden=[],
        sqlglot_name=dialect,
        min_rows=1,
        definition_checks=[lambda q, s: []],
    )
    by_name = {g.name: g for g in gates}
    assert by_name["manifest present, file hashes match"].ok
    assert not by_name["val is template-disjoint from train"].ok


def test_preflight_fails_on_tampered_file(tmp_path, dialect):
    pf = _load_preflight()
    arm = tmp_path / "B1"
    _write_arm(arm, [_chat("SELECT COUNT(*) AS cnt FROM t", "a")], [])
    (arm / "val.jsonl").write_text("not json", encoding="utf-8")
    gates = pf.check_arm(
        arm,
        golden=[],
        sqlglot_name=dialect,
        min_rows=1,
        definition_checks=[lambda q, s: []],
    )
    by_name = {g.name: g for g in gates}
    assert not by_name["all arm files parse as JSONL"].ok
    assert not by_name["manifest present, file hashes match"].ok


def test_preflight_catches_definition_and_twin(tmp_path, dialect):
    pf = _load_preflight()
    sql = "SELECT COUNT(*) AS cnt FROM orders WHERE amount_cents > 1"
    train = [_chat(sql, "a", "What is the MRR?")]
    arm = tmp_path / "B1"
    _write_arm(arm, train, [])
    gates = pf.check_arm(
        arm,
        golden=[SimpleNamespace(id="g9", sql=sql)],
        sqlglot_name=dialect,
        min_rows=1,
        definition_checks=[lambda q, s: ["mrr_status_set"] if "MRR" in q else []],
    )
    by_name = {g.name: g for g in gates}
    assert not by_name["golden twins = 0 (train, val, val_paraphrase)"].ok
    assert not by_name["definition conflicts = 0 (both rule sets)"].ok


def test_skeleton_cap_limits_rows_per_skeleton(dialect):
    rows = [{"meta": {"template": f"t{i}"}, "messages": []} for i in range(40)]
    cands = []
    for i, row in enumerate(rows):
        cands.append(
            {
                "rec": row,
                "bucket": "single",
                "kind": "template",
                "template": f"t{i}",
                "tmpl_cap": None,
                "sql_key": f"SELECT {i}",
                "origin_key": f"SELECT {i}",
                "idiom": False,
                "skeleton": (("orders",), 0, (False, False, False)),
            }
        )
    chosen = bd._select_b1(cands, {"single": 40}, seed=0)["single"]
    assert len(chosen) == bd.B1_SKELETON_CAP
    assert bd.b1_skeleton("SELECT a FROM t1 JOIN t2 ON 1=1", dialect) == (
        ("t1", "t2"),
        1,
        (False, False, False),
    )


def test_select_for_verbalize_caps_chunks_and_phase(dialect):
    pool = []
    for i in range(120):  # single-table SQL, each with its own skeleton-free literal
        pool.append(
            {
                "sql": f"SELECT COUNT(*) AS cnt FROM t{i % 9} WHERE a_{i} > {i}",
                "tables": [f"t{i % 9}"],
                "pattern": "filtered_count",
                "template": f"tt{i % 5}",
                "question": f"q{i}",
            }
        )
    for i in range(40):  # join1 SQL
        pool.append(
            {
                "sql": (
                    "SELECT o.id FROM orders o JOIN customers c ON c.id = o.customer_id "
                    f"WHERE o.b_{i} > {i}"
                ),
                "tables": ["orders", "customers"],
                "pattern": "fk_join",
                "template": f"jj{i}",
                "question": f"qj{i}",
            }
        )
    records, report = bd.select_for_verbalize(
        pool,
        n_sql=60,
        chunk=20,
        sqlglot_name=dialect,
        golden=[],
        all_tables={f"t{i}" for i in range(9)} | {"orders", "customers"},
    )
    assert len({r["sql"] for r in records}) == len(records)  # distinct SQL
    assert report["per_bucket"]["join1"] <= round(0.25 * 60)
    phases = Counter(r["phase"] for r in records)
    assert all(v <= 20 for v in phases.values())
    assert report["tables_covered"] == 11
    assert all(r["phase"].startswith("chunk_") for r in records)
