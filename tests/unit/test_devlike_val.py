"""val_devlike builder: dev golden items only, training-row format, shared prompt builder.

Uses the real golden files (read-only, no database). The context builder is a fake that records
what it was asked for.
"""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from training.data_gen import devlike_val as dv  # noqa: E402

from t2sql.core.profile import load_profile  # noqa: E402
from t2sql.dialects import get_dialect  # noqa: E402
from t2sql.generation.prompt import build_messages  # noqa: E402
from t2sql.validation.golden import load_all_golden  # noqa: E402
from t2sql.validation.splits import split_of  # noqa: E402

REF_NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
KNOWN = ["customers", "subscriptions", "orders", "payments", "invoices", "users", "logins"]
SQLGLOT = get_dialect(load_profile(REPO / "data" / "profiles" / "saas.yaml").dialect).sqlglot_name


@pytest.fixture(scope="module")
def items():
    return load_all_golden(REPO / "data" / "eval" / "golden")


def fake_context(rec):
    return f"CTX[{rec['question']}]"


def build(items):
    return dv.build_devlike(items, fake_context, REF_NOW, KNOWN, SQLGLOT)


def test_only_dev_items_are_built(items):
    rows = build(items)
    dev = [i for i in items if split_of(i.template) == "dev"]
    assert len(rows) == len(dev) > 0
    dev_templates = {i.template for i in dev}
    row_templates = {r["meta"]["template"] for r in rows}
    assert row_templates == dev_templates


def test_no_test_ids_or_templates_reach_the_file(items):
    test_items = [i for i in items if split_of(i.template) == "test"]
    assert test_items, "golden set must have test items for this check to mean anything"
    test_templates = {i.template for i in test_items}
    test_questions = {i.question for i in test_items}
    rows = build(items)
    text = json.dumps(rows, ensure_ascii=False)
    for row in rows:
        assert row["meta"]["template"] not in test_templates
    for question in test_questions:
        assert question not in text, "a test question leaked into val_devlike"


def test_dev_filter_refuses_a_test_only_list(items):
    test_items = [i for i in items if split_of(i.template) == "test"]
    assert dv.dev_items(test_items) == []


def test_rows_use_shared_prompt_builder_and_context(items):
    dev = [i for i in items if split_of(i.template) == "dev"]
    rows = build(items)
    for item, row in zip(dev, rows, strict=True):
        system, user, answer = row["messages"]
        expected = build_messages(item.question, f"CTX[{item.question}]", REF_NOW)
        assert system == expected[0]
        assert user == expected[1]
        assert user["content"].endswith(f"## Question\n{item.question}")
        assert answer["role"] == "assistant"


def test_answer_is_golden_sql_with_empty_assumptions(items):
    dev = [i for i in items if split_of(i.template) == "dev"]
    rows = build(items)
    for item, row in zip(dev, rows, strict=True):
        answer = json.loads(row["messages"][-1]["content"])
        assert answer == {"sql": item.sql, "assumptions": []}


def test_context_builder_receives_gold_tables(items):
    seen = []

    def spy(rec):
        seen.append(rec)
        return "CTX"

    dv.build_devlike(items, spy, REF_NOW, KNOWN, SQLGLOT)
    assert seen and all(isinstance(rec["tables"], list) for rec in seen)
    assert any(rec["tables"] for rec in seen)
