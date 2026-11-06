"""Schema-side augmentation: names kept, gold kept, PII hidden, budget, determinism."""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[2]))
from training.data_gen import schema_aug as sa  # noqa: E402

from t2sql.core.dictionary_models import Dictionary  # noqa: E402
from t2sql.core.schema_models import ColumnInfo, ForeignKey, SchemaInfo, TableInfo  # noqa: E402
from t2sql.generation.prompt import build_messages  # noqa: E402

REF = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
PII = "card_token"


def _col(name, dtype="integer"):
    return ColumnInfo(name=name, data_type=dtype, nullable=True)


def _schema(extra_tables=0, cols_extra=0):
    def fk(col, ref):
        return ForeignKey(columns=(col,), ref_table=ref, ref_columns=("id",))

    tables = [
        TableInfo(
            "orders",
            (_col("id"), _col("org_id"), _col("amount_cents"), _col("status", "text")),
            ("id",),
            (fk("org_id", "organizations"),),
        ),
        TableInfo(
            "invoices",
            (_col("id"), _col("org_id"), _col("amount_cents"), _col("status", "text")),
            ("id",),
            (fk("org_id", "organizations"),),
        ),
        TableInfo("organizations", (_col("id"), _col("name", "text")), ("id",)),
        TableInfo(
            "users",
            (_col("id"), _col("org_id"), _col("email", "text"), _col(PII, "text")),
            ("id",),
            (fk("org_id", "organizations"),),
        ),
        TableInfo("employees", (_col("id"), _col("hire_date", "date")), ("id",)),
        TableInfo("plans", (_col("id"), _col("name", "text")), ("id",)),
    ]
    for i in range(extra_tables):
        tables.append(TableInfo(f"misc_{i:02d}", (_col("id"), _col(f"note_{i}", "text")), ("id",)))
    for i in range(cols_extra):
        tables[0] = TableInfo(
            "orders", tables[0].columns + (_col(f"extra_{i}"),), ("id",), tables[0].foreign_keys
        )
    return SchemaInfo(tables=tuple(tables))


def _dictionary():
    def table(desc, cols=None):
        return {"description": desc, "columns": cols or {}}

    return Dictionary.model_validate(
        {
            "meta": {"id": "fake", "dialect": "postgres", "version": 1},
            "tables": {
                "orders": table("Customer orders. Paid and unpaid."),
                "invoices": table("Invoices billed to organizations."),
                "organizations": table("Customers."),
                "users": table("Login accounts.", {PII: {"pii": True, "description": "token"}}),
                "employees": table("Staff members."),
                "plans": table("Price plans."),
                **{f"misc_{i:02d}": table(f"Misc table {i}.") for i in range(12)},
            },
        }
    )


def _rows():
    """Messages-format rows built with the real builder (context = fake text)."""
    out = []
    for i, (sql, q) in enumerate(
        [
            ("SELECT count(*) FROM orders", "How many orders are there?"),
            ("SELECT name FROM organizations WHERE id = 3", "Which organization is number three?"),
            ("SELECT id FROM invoices", "List invoice ids."),
        ]
    ):
        ctx = f"## Tables\nTABLE orders(id integer)  -- row {i}"
        msgs = build_messages(q, ctx, REF)
        answer = json.dumps({"sql": sql, "assumptions": []})
        out.append(
            {
                "messages": [*msgs, {"role": "assistant", "content": answer}],
                "meta": {"pattern": "p", "template": f"t{i}", "kind": "template", "tables": []},
            }
        )
    return out


def _table_names(text):
    return [
        line.split("(")[0].removeprefix("TABLE ")
        for line in text.splitlines()
        if line.startswith("TABLE ")
    ]


def test_names_preserved_and_gold_present():
    schema, d = _schema(), _dictionary()
    gold = ["orders", "organizations"]
    contexts = sa.shuffled_contexts(schema, d, REF, gold, seed=1, variants=5)
    assert len(contexts) == 5
    for text in contexts:
        names = _table_names(text)
        assert set(gold) <= set(names)
        for t in names:
            assert t in schema.table_names
        for table in schema.tables:
            if table.name not in names:
                continue
            line = next(
                line for line in text.splitlines() if line.startswith(f"TABLE {table.name}(")
            )
            body = line[
                len(table.name) + 7 : line.index(")  --") if ")  --" in line else line.rindex(")")
            ]
            shown_cols = {c.strip().split(" ")[0] for c in body.split(",")}
            assert shown_cols == {c.name for c in table.columns if c.name != PII}


def test_pii_never_shown_and_dictionary_flags_kept():
    schema, d = _schema(), _dictionary()
    for seed in range(20):
        for text in sa.shuffled_contexts(schema, d, REF, ["users"], seed=seed, variants=3):
            assert PII not in text
    # The original dictionary is untouched by augmentation (flags still block the column).
    sa.shuffled_contexts(schema, d, REF, ["users"], seed=0, variants=4)
    assert ("users", PII) in d.blocked_columns()


def test_inputs_are_not_modified():
    schema, d = _schema(), _dictionary()
    before_order = [t.name for t in schema.tables]
    before_cols = [c.name for c in schema.table("orders").columns]
    sa.shuffled_contexts(schema, d, REF, ["orders"], seed=3, variants=4)
    assert [t.name for t in schema.tables] == before_order
    assert [c.name for c in schema.table("orders").columns] == before_cols
    assert d.tables["invoices"].description == "Invoices billed to organizations."


def test_deterministic_for_same_seed_and_different_across_seeds():
    schema, d = _schema(extra_tables=6), _dictionary()
    a = sa.shuffled_contexts(schema, d, REF, ["orders", "users"], seed=7, variants=3)
    b = sa.shuffled_contexts(schema, d, REF, ["orders", "users"], seed=7, variants=3)
    c = sa.shuffled_contexts(schema, d, REF, ["orders", "users"], seed=8, variants=3)
    assert a == b
    assert a != c


def test_variants_differ_from_each_other_and_from_original():
    schema, d = _schema(extra_tables=6, cols_extra=3), _dictionary()
    from t2sql.retrieval.context import render_context

    original = render_context(schema, d, REF, tables={"orders", "invoices"})
    variants = sa.shuffled_contexts(schema, d, REF, ["orders"], seed=5, variants=4)
    assert len(set(variants)) > 1
    assert original not in variants


def test_token_budget_respected(monkeypatch):
    schema, d = _schema(extra_tables=12, cols_extra=60), _dictionary()
    for seed in range(5):
        for text in sa.shuffled_contexts(schema, d, REF, ["orders"], seed=seed, variants=3):
            assert len(text) / sa.CHARS_PER_TOKEN <= sa.TOKEN_BUDGET
    # Tighter budget forces trimming of distractors; gold must survive.
    monkeypatch.setattr(sa, "TOKEN_BUDGET", 120)
    for text in sa.shuffled_contexts(schema, d, REF, ["orders"], seed=1, variants=3):
        assert len(text) / sa.CHARS_PER_TOKEN <= 120
        assert "TABLE orders(" in text
    # Gold alone too big for the budget: no variant at all, never a context without gold.
    monkeypatch.setattr(sa, "TOKEN_BUDGET", 5)
    assert sa.shuffled_contexts(schema, d, REF, ["orders"], seed=1, variants=2) == []


def test_unknown_gold_table_raises():
    with pytest.raises(ValueError):
        sa.shuffled_contexts(_schema(), _dictionary(), REF, ["nope"], seed=0)


def test_augment_rows_keeps_answer_question_and_template():
    schema, d = _schema(extra_tables=3), _dictionary()
    rows = _rows()
    out = sa.augment_rows(rows, schema, d, REF, seed=0, fraction=1.0, sqlglot_dialect="postgres")
    assert len(out) == len(rows)
    for new, old in zip(out, rows, strict=True):
        assert new["kind"] == "schema_shuffle" and new["meta"]["kind"] == "schema_shuffle"
        assert new["meta"]["template"] == old["meta"]["template"]
        assert new["messages"][2] == old["messages"][2]  # answer unchanged
        assert new["messages"][0] == old["messages"][0]  # system prompt unchanged
        # Same question, rebuilt with the same builder.
        question = old["messages"][1]["content"].rpartition(sa.QUESTION_MARKER)[2]
        assert new["messages"][1]["content"].endswith(sa.QUESTION_MARKER + question)
    # Originals are not modified.
    assert all("kind" not in r for r in rows)


def test_augment_rows_skips_unknown_user_format_and_is_deterministic():
    schema, d = _schema(), _dictionary()
    rows = _rows()
    rows[0]["messages"][1]["content"] = "no marker here"
    out1 = sa.augment_rows(rows, schema, d, REF, seed=4, fraction=1.0, sqlglot_dialect="postgres")
    out2 = sa.augment_rows(rows, schema, d, REF, seed=4, fraction=1.0, sqlglot_dialect="postgres")
    assert len(out1) == len(rows) - 1
    assert out1 == out2


def test_augment_rows_fraction_selects_subset():
    schema, d = _schema(), _dictionary()
    rows = _rows() * 40
    out = sa.augment_rows(rows, schema, d, REF, seed=2, fraction=0.15, sqlglot_dialect="postgres")
    assert 0 < len(out) < len(rows)
    assert abs(len(out) / len(rows) - 0.15) < 0.08
