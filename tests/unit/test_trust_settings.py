"""New settings (trust, feedback path, several example stores) and the multi-store loader."""

import json
from pathlib import Path

import pytest

from t2sql.core.config import REPO_ROOT, TRUST_MAX_SAMPLES, Settings
from t2sql.retrieval.example_service import load_example_service

GOLDEN_DIR = REPO_ROOT / "data" / "eval" / "golden"
NEW_ENV = ("TRUST_SAMPLES", "TRUST_TEMPERATURE", "FEEDBACK_PATH", "EXAMPLES_STORE")
COUNT_SQL = "SELECT count(*) FROM organizations"


@pytest.fixture
def clean_env(monkeypatch):
    for name in NEW_ENV:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_trust_and_feedback_defaults(clean_env):
    s = Settings.from_env(env_file=None)
    assert s.trust_samples == 0  # the agreement check is off until it is measured
    assert s.trust_temperature == 0.7
    assert s.feedback_path == REPO_ROOT / "data" / "feedback" / "feedback.jsonl"
    assert TRUST_MAX_SAMPLES == 4


@pytest.mark.parametrize("value", ["0", "1", "4"])
def test_trust_samples_in_range(clean_env, value):
    clean_env.setenv("TRUST_SAMPLES", value)
    assert Settings.from_env(env_file=None).trust_samples == int(value)


@pytest.mark.parametrize("value", ["5", "-1", "two"])
def test_trust_samples_out_of_range_fails_at_start_up(clean_env, value):
    clean_env.setenv("TRUST_SAMPLES", value)
    with pytest.raises(ValueError):
        Settings.from_env(env_file=None)


@pytest.mark.parametrize("value", ["-0.1", "2.5", "hot"])
def test_trust_temperature_out_of_range_fails(clean_env, value):
    clean_env.setenv("TRUST_TEMPERATURE", value)
    with pytest.raises(ValueError):
        Settings.from_env(env_file=None)


def test_feedback_path_relative_resolves_from_repo_root(clean_env):
    clean_env.setenv("FEEDBACK_PATH", "scratch/fb.jsonl")
    assert Settings.from_env(env_file=None).feedback_path == REPO_ROOT / "scratch" / "fb.jsonl"


def test_example_stores_is_a_comma_separated_list(clean_env):
    clean_env.setenv("EXAMPLES_STORE", "data/a.jsonl, data/b.jsonl,")
    stores = Settings.from_env(env_file=None).examples_stores
    assert stores == (REPO_ROOT / "data" / "a.jsonl", REPO_ROOT / "data" / "b.jsonl")


def test_example_stores_may_not_be_empty(clean_env):
    clean_env.setenv("EXAMPLES_STORE", " , ")
    with pytest.raises(ValueError):
        Settings.from_env(env_file=None)


# Multi-store loader ----------------------------------------------------------------------------

PII = {"email"}


def _store(path: Path, rows: list[tuple[str, str]]) -> Path:
    lines = []
    for question, sql in rows:
        user = "Schema...\n## Question\n" + question
        reply = json.dumps({"sql": sql, "assumptions": []})
        lines.append(
            json.dumps(
                {
                    "messages": [
                        {"role": "system", "content": "rules"},
                        {"role": "user", "content": user},
                        {"role": "assistant", "content": reply},
                    ],
                    "meta": {"tables": ["organizations"], "pattern": "p", "template": "t"},
                }
            )
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _service(paths, k=3):
    return load_example_service(
        paths=list(paths), k=k, selector="lexical", golden_dir=GOLDEN_DIR, pii_names=PII
    )


def test_two_stores_are_concatenated(tmp_path):
    a = _store(tmp_path / "a.jsonl", [("count the widgets sold", COUNT_SQL)])
    b = _store(tmp_path / "b.jsonl", [("count the gadgets sold", COUNT_SQL)])
    service = _service([a, b])
    assert len(service) == 2
    questions = {e.question for e in service.select("count the widgets and gadgets sold", [])}
    assert questions == {"count the widgets sold", "count the gadgets sold"}


def test_missing_store_is_skipped_and_the_rest_still_count(tmp_path, caplog):
    good = _store(tmp_path / "good.jsonl", [("count the widgets sold", COUNT_SQL)])
    with caplog.at_level("WARNING", logger="t2sql.examples"):
        service = _service([tmp_path / "missing.jsonl", good])
    assert service.enabled and len(service) == 1
    assert "missing.jsonl" in caplog.text


def test_all_stores_missing_serves_without_examples(tmp_path):
    service = _service([tmp_path / "x.jsonl", tmp_path / "y.jsonl"])
    assert service.enabled is False


def test_corrupt_store_is_skipped_not_fatal(tmp_path):
    bad = tmp_path / "bad.jsonl"
    bad.write_text("not json at all\n", encoding="utf-8")
    good = _store(tmp_path / "good.jsonl", [("count the widgets sold", COUNT_SQL)])
    service = _service([bad, good])
    assert len(service) == 1

