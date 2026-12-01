"""Unit tests for the test-split spend ledger (temp ledger, freeze check monkeypatched)."""

import json

import pytest

from t2sql.core import test_ledger
from t2sql.core.test_ledger import check_and_record, config_hash

CONFIG = {"model": "m.gguf", "prompt_version": "v2", "mode": "retrieved", "split": "test"}


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(test_ledger, "_freeze_problems", lambda: [])
    return tmp_path / "TEST_SPENDS.jsonl"


def _rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_config_hash_is_key_order_independent_and_16_hex():
    reordered = dict(reversed(list(CONFIG.items())))
    assert config_hash(CONFIG) == config_hash(reordered)
    assert len(config_hash(CONFIG)) == 16
    assert config_hash(CONFIG) != config_hash({**CONFIG, "mode": "all"})


def test_new_config_is_recorded(ledger):
    row = check_and_record(CONFIG, "first", ledger_path=ledger)
    assert set(row) == {"date", "label", "config_hash", "config", "forced"}
    assert row["label"] == "first"
    assert row["config_hash"] == config_hash(CONFIG)
    assert row["config"] == CONFIG
    assert row["forced"] is False
    assert row["date"].endswith("+00:00")
    assert _rows(ledger) == [row]


def test_repeat_of_same_config_is_refused(ledger):
    check_and_record(CONFIG, "first", ledger_path=ledger)
    with pytest.raises(test_ledger.TestSpendError, match="first"):
        check_and_record(CONFIG, "again", ledger_path=ledger)
    assert len(_rows(ledger)) == 1


def test_force_allows_respend_and_marks_row(ledger):
    check_and_record(CONFIG, "first", ledger_path=ledger)
    row = check_and_record(CONFIG, "second", force=True, ledger_path=ledger)
    assert row["forced"] is True
    assert [r["label"] for r in _rows(ledger)] == ["first", "second"]


def test_different_config_of_same_held_out_set_is_refused(ledger):
    # Entry 050: a held-out set is spent once, whatever the config.
    check_and_record(CONFIG, "first", ledger_path=ledger)
    with pytest.raises(test_ledger.TestSpendError, match="spent once"):
        check_and_record({**CONFIG, "repair": True}, "repair", ledger_path=ledger)
    assert len(_rows(ledger)) == 1


def test_different_set_is_allowed(ledger):
    check_and_record(CONFIG, "first", ledger_path=ledger)
    hard = {**CONFIG, "target": "hard", "split": "hard"}
    row = check_and_record(hard, "hard", ledger_path=ledger)
    assert row["forced"] is False
    assert len(_rows(ledger)) == 2


def test_dev_runs_are_not_limited_by_the_one_spend_rule(ledger):
    dev = {**CONFIG, "split": "dev"}
    check_and_record(dev, "d1", ledger_path=ledger)
    check_and_record({**dev, "repair": True}, "d2", ledger_path=ledger)
    assert len(_rows(ledger)) == 2


def test_force_respend_of_a_set_is_marked(ledger):
    check_and_record(CONFIG, "first", ledger_path=ledger)
    row = check_and_record({**CONFIG, "repair": True}, "second", force=True, ledger_path=ledger)
    assert row["forced"] is True


def test_has_spend_finds_only_the_recorded_config(ledger):
    assert test_ledger.has_spend(CONFIG, ledger_path=ledger) is False
    check_and_record(CONFIG, "first", ledger_path=ledger)
    assert test_ledger.has_spend(CONFIG, ledger_path=ledger) is True
    assert test_ledger.has_spend({**CONFIG, "repair": True}, ledger_path=ledger) is False


def test_freeze_failure_refuses_and_writes_nothing(ledger, monkeypatch):
    monkeypatch.setattr(test_ledger, "_freeze_problems", lambda: ["file changed: x.yaml"])
    with pytest.raises(test_ledger.TestSpendError, match="x.yaml"):
        check_and_record(CONFIG, "first", ledger_path=ledger)
    assert not ledger.exists()
