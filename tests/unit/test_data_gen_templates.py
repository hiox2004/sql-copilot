import importlib.util
import pathlib

from t2sql.core.dictionary_models import Dictionary
from t2sql.core.schema_models import ColumnInfo, ForeignKey, SchemaInfo, TableInfo

_p = pathlib.Path(__file__).parents[2] / "training" / "data_gen" / "templates.py"
_spec = importlib.util.spec_from_file_location("data_gen_templates", _p)
tpl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tpl)


def col(name, typ="text", enum=()):
    return ColumnInfo(name, typ, True, tuple(enum))


SCHEMA = SchemaInfo(
    (
        TableInfo("regions", (col("id", "integer"), col("name")), ("id",)),
        TableInfo(
            "shops",
            (col("id", "integer"), col("name"), col("region_id", "integer")),
            ("id",),
            (ForeignKey(("region_id",), "regions", ("id",)),),
        ),
        TableInfo(
            "sales",
            (
                col("id", "integer"),
                col("shop_id", "integer"),
                col("amount_cents", "bigint"),
                col("status", enum=("paid", "open")),
                col("created_at", "timestamp with time zone"),
                col("card_number"),
                col("score", "integer"),
            ),
            ("id",),
            (ForeignKey(("shop_id",), "shops", ("id",)),),
        ),
    )
)

DICT = Dictionary.model_validate(
    {
        "meta": {"id": "t", "dialect": "x", "version": 1},
        "tables": {
            "sales": {
                "description": "Sales.",
                "synonyms": ["purchases"],
                "columns": {"card_number": {"pii": True}, "score": {"pii": True}},
            }
        },
    }
)

WANT = {
    "count", "filtered_count", "group_count", "sum", "avg", "top_n", "last_n_days",
    "fk_join", "two_hop_join", "anti_join", "having", "ratio", "month_bucket",
}  # fmt: skip


def test_all_patterns_present():
    assert WANT <= {c.pattern for c in tpl.generate_all(SCHEMA, DICT, 1)}


def test_deterministic_per_seed():
    assert tpl.generate_all(SCHEMA, DICT, 3) == tpl.generate_all(SCHEMA, DICT, 3)


def test_no_pii_no_now_dollars():
    cands = tpl.generate_all(SCHEMA, DICT, 2)
    for c in cands:
        assert "card_number" not in c.sql and "score" not in c.sql
        assert "NOW()" not in c.sql.upper()
    assert any("amount_cents / 100.0" in c.sql for c in cands)
    assert any("2026-11-05 12:00:00+00" in c.sql for c in cands if c.pattern == "last_n_days")
    top = next(c for c in cands if c.pattern == "top_n")
    assert "ORDER BY" in top.sql and ", id ASC" in top.sql


def test_uses_dictionary_synonym_and_tables():
    cands = tpl.generate_all(SCHEMA, DICT, 0)
    assert any("purchases" in c.question for c in cands)
    two = next(c for c in cands if c.pattern == "two_hop_join")
    assert two.tables == ("sales", "shops", "regions")


NEW = {
    "negation", "multi_filter", "distinct_count", "distinct_values", "max_min",
    "exists_filter", "group_agg", "time_window",
}  # fmt: skip


def test_new_patterns_present_and_safe():
    cands = tpl.generate_all(SCHEMA, DICT, 1)
    assert NEW <= {c.pattern for c in cands}
    for c in cands:
        assert "card_number" not in c.sql and "score" not in c.sql
        assert "NOW()" not in c.sql.upper()
    assert any(" <> " in c.sql for c in cands if c.pattern == "negation")


def test_two_hop_variants_and_limits():
    cands = [c for c in tpl.generate_all(SCHEMA, DICT, 1) if c.pattern == "two_hop_join"]
    assert len(cands) >= 3
    assert any("LIMIT" in c.sql for c in cands)


def test_metric_patterns_use_dictionary_metrics():
    d = Dictionary.model_validate(
        {
            "meta": {"id": "t", "dialect": "x", "version": 1},
            "tables": {"sales": {"description": "Sales."}},
            "metrics": {
                "big_sales": {
                    "description": "Number of big sales.",
                    "sql": "SELECT COUNT(*) AS n FROM sales WHERE created_at > {today} - "
                    "INTERVAL '{w} days'",
                    "owner": "me",
                    "rationale": "Test.",
                    "parameters": {"w": {"default": 30, "description": "Window."}},
                }
            },
        }
    )
    ms = [c for c in tpl.generate_all(SCHEMA, d, 0) if c.pattern == "metric"]
    assert len(ms) >= 4
    assert all("{" not in c.sql and "2026-11-05 12:00:00+00" in c.sql for c in ms)


def test_humanise_bad_examples():
    assert tpl.humanise("created_at") == "creation date"
    assert tpl.humanise("hired_at") == "hire date"
    assert tpl.humanise("canceled_at") == "cancellation date"
    assert tpl.humanise("mrr_cents") == "monthly recurring revenue"
    assert tpl.humanise("unit_price_cents") == "unit price"
    assert tpl.humanise("request_date") == "request date"
    assert tpl.humanise("campaign_id") == "campaign id"


def test_singular_and_mass_nouns():
    assert tpl.singular("transactions") == "transaction"
    assert tpl.singular("addresses") == "address"
    assert tpl.singular("categories") == "category"
    assert tpl.singular("api usage") == "api usage"
    assert tpl._mass_fix("api usage") == "api usage records"
