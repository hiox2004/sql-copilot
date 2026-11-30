"""PROFILE_ID: which database profile the API serves. No database: psycopg and the dialect
are faked.

The fake dialect records the arguments of `introspect`, so the tests can check that the profile's
`include_views` reaches the schema read, exactly as `scripts/run_rag_eval.py --profile` does.
"""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from api.main import Copilot, create_app

from api import main as api_main
from t2sql.core.config import REPO_ROOT, Settings
from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.retrieval.example_service import ExampleService
from t2sql.validation.golden import load_all_golden

SAAS_DICT = REPO_ROOT / "data" / "dictionaries" / "saas.yaml"
SEM_DICT = REPO_ROOT / "data" / "dictionaries" / "saas_sem.yaml"
GOLDEN_DIR = REPO_ROOT / "data" / "eval" / "golden"


class RecordingDialect:
    """Stands in for the postgres adapter. Returns one raw table, plus one view when asked."""

    sqlglot_name = "postgres"

    def __init__(self) -> None:
        self.calls: list[tuple[str, bool]] = []

    def introspect(self, conn, schema_name, include_views=False) -> SchemaInfo:
        self.calls.append((schema_name, include_views))
        tables = [TableInfo("organizations", (ColumnInfo("id", "integer", False),))]
        if include_views:
            tables.append(TableInfo("v_revenue", (ColumnInfo("amount_usd", "numeric", True),)))
        return SchemaInfo(tuple(tables))


@pytest.fixture
def fakes(monkeypatch):
    """A fake dialect and a fake connection, installed where the API looks them up."""
    dialect = RecordingDialect()
    monkeypatch.setattr(api_main, "get_dialect", lambda name: dialect)
    monkeypatch.setattr(
        api_main.psycopg,
        "connect",
        lambda dsn: SimpleNamespace(closed=False, close=lambda: None, rollback=lambda: None),
    )
    return dialect


def _settings(monkeypatch, profile_id: str | None) -> Settings:
    if profile_id is None:
        monkeypatch.delenv("PROFILE_ID", raising=False)
    else:
        monkeypatch.setenv("PROFILE_ID", profile_id)
    return Settings.from_env(env_file=None)


def _copilot(settings: Settings) -> Copilot:
    return Copilot(
        settings,
        ask=lambda messages: None,
        examples=ExampleService([], selector="lexical", k=0),
    )


def test_default_profile_is_saas_and_unchanged(monkeypatch, fakes):
    settings = _settings(monkeypatch, None)
    assert settings.profile_id == "saas"
    assert settings.profile_path == REPO_ROOT / "data" / "profiles" / "saas.yaml"

    copilot = _copilot(settings)
    copilot._open()

    assert copilot.profile.id == "saas"
    assert copilot.dictionary == load_dictionary(SAAS_DICT)
    assert fakes.calls == [("public", False)]  # views off, same as before PROFILE_ID existed
    assert copilot._schema.table_names == {"organizations"}


def test_blank_profile_id_means_the_default(monkeypatch, fakes):
    assert _settings(monkeypatch, "  ").profile_id == "saas"


def test_saas_sem_selects_the_sem_dictionary_and_includes_the_views(monkeypatch, fakes):
    settings = _settings(monkeypatch, "saas_sem")
    assert settings.profile_path == REPO_ROOT / "data" / "profiles" / "saas_sem.yaml"

    copilot = _copilot(settings)
    copilot._open()

    assert copilot.profile.include_views is True
    assert copilot.dictionary == load_dictionary(SEM_DICT)
    assert copilot.dictionary != load_dictionary(SAAS_DICT)
    assert fakes.calls == [("public", True)]
    assert {"v_revenue", "organizations"} <= copilot._schema.table_names


def test_unknown_profile_fails_at_start_up_with_a_clear_message(monkeypatch):
    monkeypatch.setenv("PROFILE_ID", "no_such_profile")
    with pytest.raises(ValueError, match=r"PROFILE_ID='no_such_profile' has no profile file"):
        Settings.from_env(env_file=None)
    # create_app() reads the environment itself, so the same error stops the app from starting.
    with pytest.raises(ValueError, match="available profiles"):
        create_app(ask=lambda messages: None)


@pytest.mark.parametrize("bad", ["../saas", "SAAS", "saas.yaml", "saas sem", "9lives"])
def test_malformed_profile_id_is_refused_before_any_file_is_opened(monkeypatch, bad):
    monkeypatch.setenv("PROFILE_ID", bad)
    with pytest.raises(ValueError, match="PROFILE_ID must be a profile name"):
        Settings.from_env(env_file=None)


def test_golden_collision_filter_and_pii_filter_work_under_saas_sem(monkeypatch, fakes, tmp_path):
    """The example store is filtered by golden questions (profile-independent) and by the PII
    names of the selected dictionary. Under saas_sem both must still apply."""
    golden_question = load_all_golden(GOLDEN_DIR)[0].question

    def row(question: str, sql: str) -> dict:
        reply = json.dumps({"sql": sql, "assumptions": []})
        return {
            "messages": [
                {"role": "system", "content": "rules"},
                {"role": "user", "content": "Schema...\n## Question\n" + question},
                {"role": "assistant", "content": reply},
            ],
            "meta": {"tables": ["organizations"], "pattern": "p", "template": "t"},
        }

    store = tmp_path / "examples.jsonl"
    rows = [
        row(golden_question, "SELECT 1"),  # collides with a golden question: dropped
        row("how many organizations are there", "SELECT count(*) FROM organizations"),
        row("list every user email", "SELECT email FROM users"),  # pii column: dropped
    ]
    store.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    settings = replace(
        _settings(monkeypatch, "saas_sem"),
        examples_stores=(store,),
        examples_k=3,
        examples_selector="lexical",
    )
    copilot = Copilot(settings, ask=lambda messages: None)  # examples built from the profile

    assert len(copilot.examples) == 1
    assert copilot.examples.enabled
