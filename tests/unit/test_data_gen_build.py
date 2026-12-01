import json
import sys
from collections import Counter, namedtuple
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parents[2]))
from training.data_gen import build_dataset as bd  # noqa: E402

Candidate = namedtuple("Candidate", "question sql pattern tables")
REF_NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)


def _saas_dictionary():
    """The saas dictionary: assemble_arm takes it explicitly now (no hidden default)."""
    from t2sql.core.config import REPO_ROOT
    from t2sql.retrieval.dictionary import load_dictionary

    return load_dictionary(REPO_ROOT / "data" / "dictionaries" / "saas.yaml")


def test_stratify_caps_share_per_pattern():
    cands = [Candidate(f"q{i}", f"s{i}", "a", ()) for i in range(500)]
    for p in "bcdefgh":
        cands += [Candidate(f"{p}{i}", f"{p}{i}", p, ()) for i in range(40)]
    out = bd.stratify(cands, 0.15)
    counts = Counter(c.pattern for c in out)
    assert max(counts.values()) <= 0.15 * len(out)
    assert counts["b"] == 40


def test_context_tables_include_gold_and_at_most_three_distractors():
    all_tables = [f"t{i}" for i in range(20)]
    for seed in range(50):
        picked, catalog = bd.pick_context_tables(
            ["orders"],
            ["orders", "users", "plans", "invoices"],
            all_tables + ["orders"],
            f"k{seed}",
        )
        assert "orders" in picked
        if not catalog:
            assert 2 <= len(picked) <= 4
        assert len(picked) <= bd.MAX_CONTEXT_TABLES


def test_context_tables_are_deterministic_and_cap_at_six():
    gold = ["a", "b", "c", "d", "e"]
    first = bd.pick_context_tables(gold, ["x"], ["x", "y"], "same")
    second = bd.pick_context_tables(gold, ["x"], ["x", "y"], "same")
    assert first == second
    assert len(first[0]) <= bd.MAX_CONTEXT_TABLES


def test_fallback_rows_use_catalog_with_at_most_four_detailed_and_gold_forced():
    all_tables = [f"t{i}" for i in range(20)]
    fallbacks = 0
    for seed in range(400):
        picked, catalog = bd.pick_context_tables(["g1"], ["d1", "d2"], all_tables, f"f{seed}")
        if catalog:
            fallbacks += 1
            assert "g1" in picked
            assert len(picked) <= bd.FALLBACK_DETAILED
    assert fallbacks > 0


def test_fallback_share_is_roughly_ten_percent():
    keys = [f"r{i}" for i in range(4000)]
    share = sum(bd.pick_context_tables(["g"], ["d1"], ["g", "d1", "d2"], k)[1] for k in keys)
    assert 0.07 < share / len(keys) < 0.13


def test_is_val_is_stable_and_near_ten_percent():
    keys = [f"tpl{i}" for i in range(3000)]
    share = sum(bd.is_val(k) for k in keys) / len(keys)
    assert 0.06 < share < 0.14
    assert bd.is_val("tpl1") == bd.is_val("tpl1")


def test_curve_subsets_are_nested_and_sized():
    train = [{"id": i} for i in range(200)]
    subs = bd.curve_subsets(train, seed=0)
    ids25 = {r["id"] for r in subs["train_25"]}
    ids50 = {r["id"] for r in subs["train_50"]}
    assert len(ids25) == 50 and len(ids50) == 100
    assert ids25 <= ids50 <= set(range(200))
    assert bd.curve_subsets(train, seed=0) == subs


def test_load_extra_tags_kind(tmp_path):
    path = tmp_path / "repair_pairs.jsonl"
    rows = [
        {"kind": "repair", "messages": [{"role": "user", "content": "q"}]},
        {"messages": [{"role": "user", "content": "q2"}]},
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    out = bd.load_extra(path)
    assert [r["meta"]["kind"] for r in out] == ["repair", "repair_pairs"]
    assert all("template" in r["meta"] for r in out)


def test_manifest_counts_and_hashes():
    rows = [
        {"meta": {"pattern": "p", "kind": "template"}},
        {"meta": {"pattern": "q", "kind": "t", "style": "formal"}},
    ]
    man = bd.build_manifest({"train": rows}, {"train": "abc"}, seed=0, inputs={"pool": {}})
    assert man["files"]["train"]["rows"] == 2
    assert man["files"]["train"]["sha256"] == "abc"
    assert man["files"]["train"]["per_pattern"] == {"p": 1, "q": 1}
    assert man["files"]["train"]["per_style"] == {"template": 1, "formal": 1}
    assert man["seed"] == 0
    assert man["inputs"] == {"pool": {}}


def test_pool_records_sorted_and_plain():
    cands = [
        SimpleNamespace(
            question="b", sql="SELECT 2", pattern="z", template="z|t", gold_tables=["t"]
        ),
        SimpleNamespace(
            question="a", sql="SELECT 1", pattern="a", template="a|t", gold_tables=["t"]
        ),
    ]
    rows = bd.pool_records(cands)
    assert [r["pattern"] for r in rows] == ["a", "z"]
    assert set(rows[0]) == {"sql", "tables", "pattern", "template", "question"}


def test_verify_with_progress_prints_and_counts_rejections(capsys):
    class FakeVerifier:
        rejected = Counter()

        def check(self, cand):
            return None if cand % 2 == 0 else "empty_result"

    cands = list(range(250))
    kept = bd.verify_with_progress(cands, FakeVerifier(), out=print)
    assert len(kept) == 125
    out = capsys.readouterr().out
    assert "verified 100/250" in out and "verified 250/250" in out


def test_make_verifier_passes_shape_cap_only_when_supported():
    class WithCap:
        def __init__(self, execute, shapes, questions, dialect, shape_cap=1):
            self.shape_cap = shape_cap

    class Without:
        def __init__(self, execute, shapes, questions, dialect):
            pass

    import training.data_gen.verify as verify_mod

    original = verify_mod.Verifier
    try:
        verify_mod.Verifier = WithCap
        v, capped = bd.make_verifier(None, set(), [], None, shape_cap=4)
        assert capped and v.shape_cap == 4
        verify_mod.Verifier = Without
        _, capped = bd.make_verifier(None, set(), [], None, shape_cap=4)
        assert capped is False
    finally:
        verify_mod.Verifier = original


def test_paraphrase_rows_cap_three_per_sql():
    rows = [
        {
            "sql": "SELECT 1 FROM t0",
            "tables": ["t0"],
            "pattern": "p",
            "candidates": [{"style": s, "question": f"q{s}"} for s in "abcde"],
        },
        {"sql": "", "candidates": [{"style": "a", "question": "x"}]},
    ]
    out = bd.paraphrase_rows(rows)
    assert len(out) == 3
    assert {r["style"] for r in out} == {"a", "b", "c"}
    assert out[0]["template"] == "p|t0"


def test_compose_counts_renormalises_over_present_kinds():
    counts, _ = bd.compose_counts(
        {"template": 100, "paraphrase": 100, "repair": 0}, active_schema=True
    )
    assert counts.get("repair", 0) == 0
    assert counts["template"] > 0 and counts["paraphrase"] > 0
    assert counts["schema_shuffle"] > 0
    total = counts["template"] + counts["paraphrase"] + counts["schema_shuffle"]
    assert abs(counts["template"] / total - 0.33 / 0.81) < 0.02


def test_compose_counts_limited_by_scarcest_kind():
    counts, size = bd.compose_counts(
        {"template": 1000, "paraphrase": 10, "repair": 1000}, active_schema=True
    )
    assert counts["paraphrase"] <= 10
    assert size <= 10 / (bd.TARGET_SHARES["paraphrase"] / 0.91)


def test_cap_patterns_drops_surplus():
    rows = [{"meta": {"pattern": "big"}} for _ in range(90)]
    rows += [{"meta": {"pattern": f"p{i}"}} for i in range(10)]
    out = bd.cap_patterns(rows, share=0.15)
    counts = Counter(r["meta"]["pattern"] for r in out)
    assert counts["big"] <= 0.15 * len(out)


def test_cap_skeletons_keeps_at_most_cap_per_shape():
    rows = [{"sql": f"SELECT id FROM t{i % 2} WHERE x = {i}"} for i in range(40)]
    kept = bd.cap_skeletons(rows, cap=3, seed=0, sqlglot_name=None)
    assert len(kept) == 6


def fake_pool(n: int) -> list[dict]:
    return [
        {
            "sql": f"SELECT id FROM t{i} WHERE id > {i}",
            "tables": [f"t{i}"],
            "pattern": f"pat{i % 3}",
            "template": f"pat{i % 3}|t{i}",
            "question": f"question number {i} about things",
        }
        for i in range(n)
    ]


def fake_verbalized(pool: list[dict]) -> list[dict]:
    return [
        {
            "sql": r["sql"],
            "tables": r["tables"],
            "pattern": r["pattern"],
            "candidates": [
                {"style": s, "question": f"{s} phrasing {r['question']}"}
                for s in ("formal", "colloquial", "concise")
            ],
        }
        for r in pool
    ]


def test_assemble_splits_and_composition_on_fake_pool():
    pool = fake_pool(60)
    files, stats = bd.assemble(
        pool,
        fake_verbalized(pool),
        repair=[],
        abstain=[],
        context_for=lambda rec: "## Tables\nfake\n## Business metrics\nnone",
        shuffle_fn=lambda rows, fraction: list(rows),
        dictionary=_saas_dictionary(),
        ref_now=REF_NOW,
        seed=0,
    )
    train, val, held = files["train"], files["val"], files["val_paraphrase"]
    assert train and val
    assert "repair" in stats["missing"]
    train_templates = {r["meta"]["template"] for r in train}
    assert not train_templates & {r["meta"]["template"] for r in val}
    held_questions = {r["messages"][1]["content"].split("## Question\n")[-1] for r in held}
    train_questions = {r["messages"][1]["content"].split("## Question\n")[-1] for r in train}
    assert not held_questions & train_questions
    kinds = Counter(r["meta"]["kind"] for r in train)
    assert kinds["template"] and kinds["paraphrase"]
    assert all(r["meta"]["style"] for r in train)


def test_assemble_without_verbalized_reports_missing_and_keeps_templates():
    pool = fake_pool(30)
    files, stats = bd.assemble(
        pool,
        [],
        [],
        [],
        context_for=lambda r: "ctx",
        shuffle_fn=lambda rows, f: [],
        dictionary=_saas_dictionary(),
        ref_now=REF_NOW,
        seed=0,
    )
    assert "verbalized" in stats["missing"]
    assert files["train"]
    assert all(r["meta"]["kind"] == "template" for r in files["train"])


def test_assemble_forces_nonempty_val_paraphrase():
    pool = fake_pool(3)
    files, stats = bd.assemble(
        pool,
        fake_verbalized(pool),
        [],
        [],
        context_for=lambda r: "ctx",
        shuffle_fn=lambda rows, f: [],
        dictionary=_saas_dictionary(),
        ref_now=REF_NOW,
        seed=0,
    )
    assert files["val_paraphrase"] or not any(
        r["meta"]["kind"] == "paraphrase" for r in files["train"]
    )
    assert files["val_paraphrase"], stats


def test_assemble_caps_schema_shuffle_share():
    pool = fake_pool(60)

    def greedy(rows, fraction):
        return [dict(r, meta=dict(r["meta"])) for r in rows] * 3

    files, _ = bd.assemble(
        pool,
        fake_verbalized(pool),
        [],
        [],
        context_for=lambda r: "ctx",
        shuffle_fn=greedy,
        dictionary=_saas_dictionary(),
        ref_now=REF_NOW,
        seed=0,
    )
    train = files["train"]
    shuffled = sum(r["meta"]["kind"] == "schema_shuffle" for r in train)
    assert shuffled / len(train) <= bd.TARGET_SHARES["schema_shuffle"] + bd.SHUFFLE_SLACK + 0.02


def test_assemble_abstain_only_with_flag():
    pool = fake_pool(30)
    abstain = [{"messages": [], "meta": {"kind": "abstain"}}]
    base = dict(
        context_for=lambda r: "ctx",
        shuffle_fn=lambda rows, f: [],
        dictionary=_saas_dictionary(),
        ref_now=REF_NOW,
        seed=0,
    )
    off, stats_off = bd.assemble(pool, [], [], abstain, **base)
    assert not any(r["meta"]["kind"] == "abstain" for r in off["train"])
    assert stats_off["abstain_excluded"] == 1
    on, _ = bd.assemble(pool, [], [], abstain, with_abstain=True, **base)
    assert any(r["meta"]["kind"] == "abstain" for r in on["train"])


def test_in_paraphrase_holdout_is_stable_and_about_five_percent():
    sqls = [f"SELECT {i} FROM t" for i in range(4000)]
    share = sum(bd.in_paraphrase_holdout(s) for s in sqls) / len(sqls)
    assert 0.03 < share < 0.07
    assert bd.in_paraphrase_holdout(sqls[0]) == bd.in_paraphrase_holdout(sqls[0])


def _arm_inputs():
    pool = fake_pool(60)
    repair_cand = SimpleNamespace(
        question="broken q", sql="SELECT 9", pattern="rep", template="rep|x"
    )
    repair = [bd.to_record(repair_cand, "ctx", REF_NOW, kind="repair") for _ in range(12)]
    return pool, fake_verbalized(pool), repair


def _copy_shuffle(rows, fraction):
    return [dict(r, meta=dict(r["meta"])) for r in rows]


def _arm(arm, **kw):
    pool, verb, repair = _arm_inputs()
    return bd.assemble_arm(
        pool,
        verb,
        repair,
        [],
        arm=arm,
        context_for=lambda r: "ctx",
        shuffle_fn=_copy_shuffle,
        dictionary=_saas_dictionary(),
        ref_now=REF_NOW,
        seed=0,
        **kw,
    )


def _lines(rows):
    return sorted(json.dumps(r, sort_keys=True, ensure_ascii=False) for r in rows)


def test_arms_share_val_and_val_paraphrase_and_base_templates():
    arms = {name: _arm(name)[0] for name in ("A1", "A2", "A3")}
    for split in ("val", "val_paraphrase"):
        assert _lines(arms["A1"][split]) == _lines(arms["A2"][split]) == _lines(arms["A3"][split])
    base = [
        _lines([r for r in files["train"] if r["meta"]["kind"] == "template"])
        for files in arms.values()
    ]
    assert base[0] == base[1] == base[2] and base[0]


def test_arms_are_nested_by_kind():
    a1, s1 = _arm("A1")
    a2, _ = _arm("A2")
    a3, _ = _arm("A3")
    kinds = lambda files: {r["meta"]["kind"] for r in files["train"]}  # noqa: E731
    assert "schema_shuffle" not in kinds(a1) and "repair" not in kinds(a1)
    assert "schema_shuffle" in kinds(a2) and "repair" not in kinds(a2)
    assert "repair" in kinds(a3) and "abstain" not in kinds(a3)
    assert s1["kinds"] == ["template", "paraphrase"]


def test_a4_abstain_is_blocked_without_flag_and_added_with_it():
    pool, verb, repair = _arm_inputs()
    abstain = [{"messages": [], "meta": {"kind": "abstain"}}]
    kw = dict(
        arm="A4",
        context_for=lambda r: "ctx",
        shuffle_fn=_copy_shuffle,
        dictionary=_saas_dictionary(),
        ref_now=REF_NOW,
        seed=0,
    )
    blocked, stats = bd.assemble_arm(pool, verb, repair, abstain, **kw)
    assert not any(r["meta"]["kind"] == "abstain" for r in blocked["train"])
    assert any("BLOCKED" in n for n in stats["notes"])
    allowed, _ = bd.assemble_arm(pool, verb, repair, abstain, with_abstain=True, **kw)
    assert any(r["meta"]["kind"] == "abstain" for r in allowed["train"])


def test_arm_rejects_unknown_name():
    import pytest

    with pytest.raises(ValueError):
        _arm("A9")
