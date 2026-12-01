"""Unit tests for scripts/run_rag_eval.py. No database, no model server: fakes only."""

import sys
import types
from datetime import UTC, datetime
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import run_rag_eval as rre  # noqa: E402

from t2sql.generation.prompt import build_messages, prompt_version  # noqa: E402
from t2sql.retrieval.examples import Example, ExampleStore, examples_for_eval  # noqa: E402
from t2sql.validation.golden import GoldenItem  # noqa: E402
from t2sql.validation.splits import split_of  # noqa: E402

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)

DEV_ITEM = GoldenItem(
    id="demo_01",
    template="tmpl_dev_a",
    question="How many open tickets are there?",
    sql="SELECT COUNT(*) FROM support_tickets WHERE status = 'open'",
    difficulty="easy",
)
# Find one template per split so the leak test covers both golden splits.
TEST_ITEM = GoldenItem(
    id="demo_02",
    template="tmpl_test_b",
    question="List all plans with their monthly price",
    sql="SELECT name, monthly_cents FROM plans ORDER BY monthly_cents",
    difficulty="easy",
)
GOLDEN = [DEV_ITEM, TEST_ITEM]


def _store() -> list[Example]:
    return [
        Example("How many open tickets are there?", "SELECT 1 FROM support_tickets"),  # exact
        Example(
            "Count the open tickets please",
            "select count(*) from support_tickets where status = 'open';",
        ),  # near-dup SQL of DEV_ITEM (case/space/semicolon only)
        Example(
            "Count tickets with status open",
            "SELECT COUNT(*) FROM support_tickets WHERE status = 'open' LIMIT 5",
        ),  # near-dup SQL (small change) of DEV_ITEM
        Example("Total revenue this month", "SELECT 2 FROM payments"),  # unrelated
        Example("Show the plans and prices", "SELECT name FROM plans ORDER BY name"),  # unrelated
        Example(
            "List every plan and its monthly price",
            "SELECT name, monthly_cents FROM plans ORDER BY monthly_cents",
        ),  # near-dup SQL of TEST_ITEM
    ]


def test_split_of_fixture_templates_are_golden_splits():
    assert {split_of(DEV_ITEM.template), split_of(TEST_ITEM.template)} <= {"dev", "test"}


def test_prepare_store_drops_exact_and_near_duplicates_of_either_split():
    kept = rre.prepare_store(_store(), "dev", GOLDEN).examples
    questions = {e.question for e in kept}
    assert "How many open tickets are there?" not in questions  # exact question
    assert "Count the open tickets please" not in questions  # normalised SQL equal
    assert "Count tickets with status open" not in questions  # difflib > 0.9
    assert "List every plan and its monthly price" not in questions  # test-split item too
    assert questions == {"Total revenue this month", "Show the plans and prices"}


def test_near_golden_sql_threshold():
    keys = [rre.sql_key(DEV_ITEM.sql)]
    assert rre.is_near_golden_sql(DEV_ITEM.sql, keys)
    assert not rre.is_near_golden_sql("SELECT name FROM plans", keys)


def test_lexical_selector_matches_run_baseline_path():
    # run_baseline: examples_for_eval(split, ExampleStore(rows), golden).top_examples(q, k)
    q = "how many open tickets"
    base_store = examples_for_eval("dev", ExampleStore(_store()), GOLDEN)
    store = rre.prepare_store(_store(), "dev", GOLDEN)
    via_runner = rre.select_examples_for("lexical", store, q, [], 2)
    assert via_runner == store.top_examples(q, k=2)
    assert via_runner == ExampleStore(store.examples).top_examples(q, k=2)
    # Leak-free store is a subset of run_baseline's store, so nothing extra can be shown.
    assert set(store.examples) <= set(base_store.examples)
    assert rre.select_examples_for("lexical", store, q, [], 0) == []


def test_lexical_prompt_identical_to_build_messages_on_same_store():
    store = ExampleStore([Example("Total revenue this month", "SELECT 2 FROM payments")])
    shown = rre.select_examples_for("lexical", store, "total revenue this month", [], 3)
    messages = build_messages("total revenue this month", "CTX", NOW, shown or None)
    assert shown and prompt_version(shown) == "v3"
    assert "## Similar solved questions" in messages[1]["content"]
    assert messages == build_messages("total revenue this month", "CTX", NOW, list(shown))


def test_custom_selector_dispatches_to_examples_v2(monkeypatch):
    calls = {}

    def select_examples(name, rows, question, tables, k):
        calls.update(name=name, n=len(rows), tables=tables, k=k)
        return [rows[-1]]  # returns a dict row from the store

    fake = types.ModuleType("t2sql.retrieval.examples_v2")
    fake.select_examples = select_examples
    monkeypatch.setitem(sys.modules, "t2sql.retrieval.examples_v2", fake)
    # `from t2sql.retrieval import examples_v2` reads the package attribute when the real module
    # was imported earlier by another test, so patch that too.
    monkeypatch.setattr("t2sql.retrieval.examples_v2", fake, raising=False)
    store = rre.prepare_store(_store(), "dev", GOLDEN)
    out = rre.select_examples_for("mysel", store, "q", ["support_tickets"], 1)
    assert calls == {"name": "mysel", "n": len(store), "tables": ["support_tickets"], "k": 1}
    assert out == [store.examples[-1]]


def test_custom_selector_missing_module_fails_clearly(monkeypatch):
    monkeypatch.setitem(sys.modules, "t2sql.retrieval.examples_v2", None)
    monkeypatch.delattr("t2sql.retrieval.examples_v2", raising=False)
    store = ExampleStore(_store())
    with pytest.raises(SystemExit, match="examples_v2"):
        rre.select_examples_for("mysel", store, "q", [], 1)


def test_test_split_refused_without_flag():
    parser = rre.build_parser()
    args = parser.parse_args(["--split", "test"])
    with pytest.raises(SystemExit):
        rre.validate_args(parser, args)


def test_test_split_allowed_with_flag_and_all_refused_with_examples():
    parser = rre.build_parser()
    v4 = ["--refusal-contract", "--placeholder-guard"]  # held-out sets run prompt v4 (entry 050)
    ok = parser.parse_args(["--split", "test", "--allow-test", "--examples", "0", *v4])
    rre.validate_args(parser, ok)
    assert ok.prerepair is False
    no_v4 = parser.parse_args(["--split", "test", "--allow-test", "--examples", "0"])
    with pytest.raises(SystemExit):
        rre.validate_args(parser, no_v4)
    bad = parser.parse_args(["--split", "all", "--examples", "2"])
    with pytest.raises(SystemExit):
        rre.validate_args(parser, bad)


def test_examples_bound_and_defaults():
    parser = rre.build_parser()
    args = parser.parse_args([])
    assert (args.split, args.selector, args.mode, args.examples) == ("dev", "lexical", "all", 3)
    with pytest.raises(SystemExit):
        rre.validate_args(parser, parser.parse_args(["--examples", "4"]))


def test_summary_keys_match_run_baseline_and_carry_rag_fields():
    records = [
        {
            "id": "a",
            "difficulty": "easy",
            "examples_rendered": True,
            "prompt_version": "v3",
            "seconds": 1.0,
            "json_ok": True,
            "guard_ok": True,
            "exec_ok": True,
            "match": True,
            "prompt_tokens": 100,
            "error": "",
        }
    ]
    cfg = {
        "label": "x", "mode": "all", "split": "dev", "repair": False, "retries": 0,
        "prerepair": False, "value_hints": False, "constrained_json": False, "examples": 3,
        "store_path": "s.jsonl", "store_sha256_12": "abc", "store_size": 1,
        "selector": "lexical", "git_head": "abc1234",
    }  # fmt: skip
    summary = rre.build_summary(records, cfg)
    assert rre.RUN_BASELINE_SUMMARY_KEYS <= set(summary)
    assert set(rre.RAG_SUMMARY_KEYS) <= set(summary)
    assert summary["execution_accuracy_pct"] == 100.0
    assert summary["avg_prompt_tokens"] == 100


def test_file_fingerprint_is_12_hex(tmp_path):
    path = tmp_path / "rows.jsonl"
    path.write_text("{}\n", encoding="utf-8")
    digest, size = rre.file_fingerprint(path)
    assert len(digest) == 12 and int(digest, 16) >= 0 and size == 4


def test_profile_defaults_to_saas_and_accepts_saas_sem():
    parser = rre.build_parser()
    assert parser.parse_args([]).profile == "saas"
    assert parser.parse_args(["--profile", "saas_sem"]).profile == "saas_sem"
