"""Production few-shot examples: service, settings and pipeline hook. No DB, no model."""

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from t2sql.core import config
from t2sql.core.config import REPO_ROOT, Settings
from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo
from t2sql.dialects import get_dialect
from t2sql.generation.client import Completion
from t2sql.generation.prompt import MAX_EXAMPLES
from t2sql.graph import pipeline
from t2sql.graph.pipeline import answer_question
from t2sql.retrieval import retrieve
from t2sql.retrieval.dictionary import load_dictionary, parse_dictionary
from t2sql.retrieval.example_service import ExampleService, load_example_service
from t2sql.retrieval.examples_v2 import SELECTORS
from t2sql.validation.golden import load_all_golden

TODAY = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
GOLDEN_DIR = REPO_ROOT / "data" / "eval" / "golden"
DICT_PATH = REPO_ROOT / "data" / "dictionaries" / "saas.yaml"
PII = {"email", "full_name"}


def _row(question: str, sql: str, tables=("subscriptions",)) -> dict:
    user = "Schema...\n## Question\n" + question
    reply = json.dumps({"sql": sql, "assumptions": []})
    return {
        "messages": [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": user},
            {"role": "assistant", "content": reply},
        ],
        "meta": {"tables": list(tables), "pattern": "p", "template": "t"},
    }


def _write(path: Path, rows: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


GOOD = [
    _row("how many active subscriptions are there", "SELECT count(*) FROM subscriptions"),
    _row("total mrr from active subscriptions", "SELECT sum(mrr_cents) FROM subscriptions"),
    _row(
        "list subscriptions that are past due",
        "SELECT id FROM subscriptions WHERE status = 'past_due'",
    ),
    _row("count subscriptions per plan", "SELECT plan_id, count(*) FROM subscriptions GROUP BY 1"),
    _row(
        "subscriptions canceled this month",
        "SELECT count(*) FROM subscriptions WHERE status = 'canceled'",
    ),
]


def _service(path: Path, k: int = 3, selector: str = "lexical") -> ExampleService:
    return load_example_service(
        paths=[path], k=k, selector=selector, golden_dir=GOLDEN_DIR, pii_names=PII
    )


def test_missing_store_serves_without_examples(tmp_path):
    service = _service(tmp_path / "nope.jsonl")
    assert service.enabled is False
    assert service.select("how many subscriptions", []) == []


def test_empty_store_serves_without_examples(tmp_path):
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    service = _service(empty)
    assert service.enabled is False
    assert service.select("how many subscriptions", []) == []


def test_corrupt_store_serves_without_examples(tmp_path):
    bad = tmp_path / "bad.jsonl"
    bad.write_text("this is not json\n", encoding="utf-8")
    service = _service(bad)
    assert service.enabled is False


def test_unreadable_golden_disables_examples(tmp_path):
    service = load_example_service(
        paths=[_write(tmp_path / "s.jsonl", GOOD)],
        k=3,
        selector="lexical",
        golden_dir=tmp_path / "no_such_dir",
        pii_names=PII,
    )
    assert service.enabled is False


def test_k_zero_returns_nothing_even_with_a_store(tmp_path):
    service = _service(_write(tmp_path / "s.jsonl", GOOD), k=0)
    assert service.enabled is False
    assert service.select("how many active subscriptions", ["subscriptions"]) == []


def test_k_limits_the_examples(tmp_path):
    service = _service(_write(tmp_path / "s.jsonl", GOOD), k=3)
    picked = service.select("how many subscriptions are active", ["subscriptions"])
    assert 0 < len(picked) <= 3
    assert len(picked) <= MAX_EXAMPLES
    store_questions = {r["messages"][1]["content"].split("## Question\n")[-1] for r in GOOD}
    assert all(e.question in store_questions for e in picked)


@pytest.mark.parametrize("selector", SELECTORS)
def test_every_selector_runs(tmp_path, selector):
    service = _service(_write(tmp_path / "s.jsonl", GOOD), k=2, selector=selector)
    picked = service.select("active subscriptions per plan", ["subscriptions"])
    assert len(picked) <= 2


def test_golden_question_is_never_an_example(tmp_path):
    golden_question = load_all_golden(GOLDEN_DIR)[0].question
    rows = GOOD + [_row(golden_question, "SELECT 1 FROM subscriptions")]
    service = _service(_write(tmp_path / "s.jsonl", rows), k=5)
    shown = {e.question for e in service.select(golden_question, ["subscriptions"])}
    assert golden_question not in shown
    assert len(service) == len(GOOD)


def test_examples_naming_a_pii_column_are_dropped(tmp_path):
    rows = GOOD + [
        _row("list the email of each subscriber", "SELECT email FROM users"),
        _row("subscriptions with full_name set", "SELECT full_name FROM subscriptions"),
    ]
    service = _service(_write(tmp_path / "s.jsonl", rows), k=5)
    assert len(service) == len(GOOD)
    for example in service.select("subscriber email list", ["users"]):
        assert "email" not in example.sql.lower()


def test_real_store_has_no_pii_names_when_present():
    """The production store (gitignored, so often absent) must never show a pii column name."""
    path = Settings.from_env(env_file=None).examples_stores[0]
    if not path.exists():
        pytest.skip("example store not present in this checkout")
    dictionary = load_dictionary(DICT_PATH)
    pii = {c.lower() for _, c in dictionary.blocked_columns()}
    service = load_example_service(
        paths=[path], k=3, selector="hybrid", golden_dir=GOLDEN_DIR, pii_names=pii
    )
    assert service.enabled
    for example in service.select("how many customers are there", ["organizations"]):
        words = set(f"{example.question} {example.sql}".lower().replace("(", " ").split())
        assert not {w.strip(",.;'\"") for w in words} & pii


# Settings ------------------------------------------------------------------------------------


def test_settings_constants_match_the_prompt_and_selectors():
    assert config.EXAMPLES_MAX_K == MAX_EXAMPLES
    assert config.EXAMPLE_SELECTORS == SELECTORS


def test_settings_defaults_and_validation(monkeypatch):
    for name in ("EXAMPLES_K", "EXAMPLES_STORE", "EXAMPLES_SELECTOR"):
        monkeypatch.delenv(name, raising=False)
    s = Settings.from_env(env_file=None)
    assert (s.examples_k, s.examples_selector) == (3, "hybrid")
    assert s.examples_stores == (REPO_ROOT / "data" / "training" / "examples_b1.jsonl",)

    monkeypatch.setenv("EXAMPLES_K", "0")
    assert Settings.from_env(env_file=None).examples_k == 0
    monkeypatch.setenv("EXAMPLES_K", str(MAX_EXAMPLES + 1))
    with pytest.raises(ValueError, match="EXAMPLES_K"):
        Settings.from_env(env_file=None)
    monkeypatch.setenv("EXAMPLES_K", "3")
    monkeypatch.setenv("EXAMPLES_SELECTOR", "nope")
    with pytest.raises(ValueError, match="EXAMPLES_SELECTOR"):
        Settings.from_env(env_file=None)


# Pipeline hook -------------------------------------------------------------------------------

DICTIONARY = parse_dictionary(
    """
meta:
  id: fake
  dialect: postgres
  version: 1
global_rules:
  - id: r1
    text: "Only SELECT."
tables:
  subscriptions:
    description: "Plan subscriptions."
    columns:
      status:
        description: "Subscription state."
"""
)


def _schema(n: int) -> SchemaInfo:
    tables = [TableInfo(f"tab{i:02d}", (ColumnInfo("id", "integer", False),)) for i in range(n)]
    return SchemaInfo(tuple(tables))


def _fake_db(monkeypatch) -> None:
    monkeypatch.setattr(
        pipeline, "verify_sql", lambda conn, sql, **kw: SimpleNamespace(ok=True, sql=sql, error="")
    )
    monkeypatch.setattr(
        pipeline, "run_guarded", lambda conn, sql: SimpleNamespace(columns=["n"], rows=[(1,)])
    )


def _reply_ask(sent: list):
    def ask(messages):
        sent.append(messages)
        return Completion(json.dumps({"sql": "SELECT 1", "assumptions": []}), 0.0, 1, 1)

    return ask


def test_example_selector_gets_the_retrieved_tables_and_its_examples_reach_the_prompt(monkeypatch):
    monkeypatch.setattr(retrieve, "select_tables", lambda q, s, d: ["tab01"])
    _fake_db(monkeypatch)
    seen = {}

    def selector(question, tables):
        seen["tables"] = list(tables)
        return [SimpleNamespace(question="EXAMPLE_Q", sql="SELECT 42 AS marker")]

    sent: list = []
    answer = answer_question(
        "tab01 rows",
        conn=None,
        schema=_schema(12),
        dictionary=DICTIONARY,
        dialect=get_dialect("postgres"),
        today=TODAY,
        ask=_reply_ask(sent),
        example_selector=selector,
    )
    assert answer.ok, answer.error
    assert seen["tables"] == ["tab01"]  # the same tables the pipeline retrieved
    assert "SELECT 42 AS marker" in json.dumps(sent[0])


def test_no_example_selector_keeps_the_old_prompt(monkeypatch):
    _fake_db(monkeypatch)
    sent: list = []
    answer_question(
        "how many subscriptions",
        conn=None,
        schema=_schema(2),
        dictionary=DICTIONARY,
        dialect=get_dialect("postgres"),
        today=TODAY,
        ask=_reply_ask(sent),
    )
    assert "Similar solved questions" not in json.dumps(sent[0])
