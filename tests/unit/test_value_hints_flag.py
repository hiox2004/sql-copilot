"""The value-hints switch end to end with fakes (no database, no model server).

Off must give the exact prompt the baseline has always built. On must add allowed values for
enum-like columns, and never mention a pii column. The pipeline passes the switch through.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo
from t2sql.dialects import get_dialect
from t2sql.generation.client import Completion
from t2sql.generation.prompt import build_messages
from t2sql.graph import pipeline
from t2sql.retrieval.context import render_context
from t2sql.retrieval.dictionary import parse_dictionary

TODAY = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)

DICT_TEXT = """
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
      mrr_cents:
        description: "Monthly recurring revenue in cents."
        unit: cents
  users:
    description: "People who log in."
    columns:
      email:
        pii: true
"""

DICTIONARY = parse_dictionary(DICT_TEXT)

SCHEMA = SchemaInfo(
    tables=(
        TableInfo(
            name="subscriptions",
            columns=(
                ColumnInfo(name="id", data_type="integer", nullable=False),
                ColumnInfo(
                    name="status",
                    data_type="character varying",
                    nullable=False,
                    enum_values=("active", "past_due", "trialing", "canceled"),
                ),
                ColumnInfo(name="mrr_cents", data_type="integer", nullable=False),
            ),
            primary_key=("id",),
        ),
        TableInfo(
            name="users",
            columns=(
                ColumnInfo(name="id", data_type="integer", nullable=False),
                ColumnInfo(name="email", data_type="character varying", nullable=False),
            ),
            primary_key=("id",),
        ),
    )
)


def _prompt(value_hints: bool | None) -> list[dict[str, str]]:
    if value_hints is None:  # the call as the baseline made it before the flag existed
        context = render_context(SCHEMA, DICTIONARY, TODAY, None)
    else:
        context = render_context(SCHEMA, DICTIONARY, TODAY, None, value_hints=value_hints)
    return build_messages("How many subscriptions?", context, TODAY)


def test_flag_off_gives_identical_prompt_to_default():
    assert _prompt(False) == _prompt(None)


def test_flag_on_adds_allowed_values_for_enum_column():
    text = _prompt(True)[1]["content"]
    assert "status varchar in {active, past_due, trialing, canceled}" in text


def test_flag_on_never_shows_pii_column():
    on = _prompt(True)[1]["content"]
    off = _prompt(False)[1]["content"]
    assert "email" not in on
    assert "email" not in off


def test_flag_off_has_no_hints():
    assert " in {" not in _prompt(False)[1]["content"]


def test_pipeline_passes_flag_to_model_prompt(monkeypatch):
    seen: list[str] = []

    def fake_ask(messages):
        seen.append(messages[1]["content"])
        return Completion(
            text='{"sql": "SELECT 1", "assumptions": []}',
            seconds=0.0,
            prompt_tokens=1,
            completion_tokens=1,
        )

    monkeypatch.setattr(
        pipeline,
        "verify_sql",
        lambda conn, sql, **kw: SimpleNamespace(ok=True, sql=sql, error=""),
    )
    monkeypatch.setattr(
        pipeline,
        "run_guarded",
        lambda conn, sql: SimpleNamespace(columns=["x"], rows=[(1,)]),
    )
    dialect = get_dialect("postgres")
    for flag in (False, True):
        pipeline.answer_question(
            "How many subscriptions?",
            conn=object(),
            schema=SCHEMA,
            dictionary=DICTIONARY,
            dialect=dialect,
            today=TODAY,
            ask=fake_ask,
            max_retries=0,
            value_hints=flag,
        )
    assert seen[0] == _prompt(False)[1]["content"]
    assert seen[1] == _prompt(True)[1]["content"]
