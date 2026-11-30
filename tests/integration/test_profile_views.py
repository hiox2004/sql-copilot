"""PROFILE_ID=saas_sem against the real database: the views are in the schema the API reads."""

from dataclasses import replace

import psycopg
import pytest
from api.main import Copilot

from t2sql.core.config import REPO_ROOT, Settings
from t2sql.retrieval.example_service import ExampleService

pytestmark = pytest.mark.integration


def test_saas_sem_schema_lists_the_semantic_views():
    settings = Settings.from_env(env_file=REPO_ROOT / ".env")
    settings = replace(settings, profile_id="saas_sem")
    try:
        with psycopg.connect(settings.ro_dsn):
            pass
    except psycopg.OperationalError as exc:
        pytest.skip(f"database not reachable: {exc}")

    examples = ExampleService([], "lexical", 0)
    copilot = Copilot(settings, ask=lambda messages: None, examples=examples)
    try:
        copilot._open()
        names = copilot._schema.table_names
    finally:
        copilot.shutdown()
    assert {"v_revenue", "v_mrr", "v_customers", "v_churn_events", "v_ticket_resolution"} <= names
    assert "organizations" in names
