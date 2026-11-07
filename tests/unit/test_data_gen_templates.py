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


_BAD_PHRASES = (
    " a [aeio]",
    " a u(?!n|s)",
    r" (\w+) \1 ",
    " of of ",
    " at at ",
    "  ",
    " before of ",
    " have hired at ",
)


def _lint(question: str, sql: str) -> list[str]:
    import re

    problems = []
    for pat in _BAD_PHRASES:
        if re.search(pat, f" {question} "):
            problems.append(f"pattern {pat!r}")
    # snake_case words must be output aliases or columns the SQL itself names
    for tok in re.findall(r"[A-Za-z]+(?:_[A-Za-z]+)+", question):
        if tok not in sql:
            problems.append(f"raw snake_case {tok!r}")
    return problems


def test_generated_questions_pass_grammar_lint():
    from t2sql.core.metric_render import render_metric_sql  # noqa: F401  (import check)

    cands = tpl.generate_all(SCHEMA, DICT, 0) + tpl.generate_all(SCHEMA, None, 5)
    failures = [(c.question, problems) for c in cands if (problems := _lint(c.question, c.sql))]
    assert not failures, failures[:10]


def test_article_and_synonym_fixes():
    assert tpl._a("end date") == "an end date"
    assert tpl._a("hire date") == "a hire date"
    assert tpl._a("unit price") == "a unit price"
    cands = tpl.generate_all(SCHEMA, DICT, 0)
    assert not any(" a end" in c.question or "of customers are there" in c.question for c in cands)


def test_new_window_and_case_families_present():
    want = {
        "rank_window", "top1_per_group", "running_sum", "lag_change", "quarter_bucket",
        "case_bucket", "case_ratio", "pct_of_total", "left_join_zero", "anti_join_filter",
        "distinct_per_group",
    }  # fmt: skip
    cands = tpl.generate_all(SCHEMA, DICT, 1)
    assert want <= {c.pattern for c in cands}
    for c in cands:
        if c.pattern == "left_join_zero":
            assert "COALESCE" in c.sql and "LEFT JOIN" in c.sql
        if c.pattern == "rank_window":
            assert "RANK() OVER" in c.sql


def test_every_enum_value_used_in_where():
    cands = tpl.generate_all(SCHEMA, None, 0)
    for v in ("paid", "open"):
        assert any(f"status = '{v}'" in c.sql for c in cands)


def test_boolean_columns_get_true_and_false_questions():
    schema = SchemaInfo(
        (TableInfo("plans", (col("id", "integer"), col("is_public", "boolean")), ("id",)),)
    )
    qs = [c for c in tpl.generate_all(schema, None, 0) if c.pattern == "boolean_filter"]
    assert any("= TRUE" in c.sql and "public" in c.question and "not" not in c.question for c in qs)
    assert any("= FALSE" in c.sql and "not public" in c.question for c in qs)


# --- Business-definition consistency (CLAUDE.md, dictionary metrics) ---------------------
# A question that uses a defined business term must have SQL that implements the definition.
# The fragment for each term is checked against the dictionary metric SQL (see below), so the
# rule and the dictionary cannot drift apart silently.
_BUSINESS_TERMS = {
    r"\bopen tickets?\b": "status in ('open', 'pending')",
    r"\bmrr\b": "status in ('active', 'past_due')",
    r"\brevenue\b": "status = 'succeeded'",
    r"\bchurn(ed)?\b": "status = 'canceled'",
    r"\bactive users?\b": "success",
    r"\bactive customers?\b": "status = 'active'",
    r"\bbig accounts?\b": "plan_tier = 'enterprise'",
}

BIZ = SchemaInfo(
    (
        TableInfo(
            "subscriptions",
            (
                col("id", "integer"),
                col("org_id", "integer"),
                col("plan_tier", enum=("starter", "enterprise")),
                col("status", enum=("active", "past_due", "trialing", "canceled")),
                col("mrr_cents", "bigint"),
                col("canceled_at", "timestamp with time zone"),
            ),
            ("id",),
        ),
        TableInfo(
            "support_tickets",
            (
                col("id", "integer"),
                col("category", enum=("billing", "bug")),
                col("priority", enum=("low", "high")),
                col("status", enum=("open", "pending", "solved")),
            ),
            ("id",),
        ),
        TableInfo(
            "payments",
            (
                col("id", "integer"),
                col("status", enum=("succeeded", "failed")),
                col("amount_cents", "bigint"),
                col("paid_at", "timestamp with time zone"),
            ),
            ("id",),
        ),
        TableInfo(
            "login_events",
            (
                col("id", "integer"),
                col("user_id", "integer"),
                col("success", "boolean"),
                col("occurred_at", "timestamp with time zone"),
            ),
            ("id",),
        ),
    )
)


def _business_candidates():
    variants = [
        (q, s) for table in (tpl._METRIC_VARIANTS, tpl._MORE_VARIANTS) for vs in table.values()
        for q, s in vs
    ]  # fmt: skip
    cands = [(c.question, c.sql) for c in tpl.generate_all(BIZ, None, 0)]
    cands += [(c.question, c.sql) for c in tpl.generate_all(SCHEMA, DICT, 0)]
    return cands + variants


def test_defined_business_terms_are_implemented_or_not_used():
    import re

    failures = []
    for question, sql in _business_candidates():
        q = question.lower().replace("monthly recurring revenue", "mrr")
        norm_sql = " ".join(sql.lower().split())
        for pattern, fragment in _BUSINESS_TERMS.items():
            if re.search(pattern, q) and fragment not in norm_sql:
                failures.append((question, sql, pattern))
    assert not failures, failures[:5]


def test_business_fragments_match_dictionary_metrics():
    from t2sql.retrieval.dictionary import load_dictionary

    root = pathlib.Path(__file__).parents[2]
    metric_sql = " ".join(
        m.sql.lower()
        for m in load_dictionary(root / "data/dictionaries/saas.yaml").metrics.values()
    )
    for fragment in (
        "status in ('active', 'past_due')",
        "status = 'succeeded'",
        "status = 'canceled'",
    ):
        assert fragment in metric_sql, fragment


def test_case_bucket_and_ratio_state_direction_and_null_rule():
    buckets = [c for c in tpl.generate_all(BIZ, None, 0) if c.pattern == "case_bucket"]
    assert buckets
    for c in buckets:
        assert "IS NOT NULL" in c.sql and "NULL" in c.question
        assert "strictly greater" in c.question
    ratios = [c for c in tpl.generate_all(BIZ, None, 0) if c.pattern == "case_ratio"]
    assert ratios
    assert all("NULL" in c.question for c in ratios)


def test_no_aggregate_over_cents_without_division():
    import re

    raw = re.compile(r"\b(SUM|AVG|MIN|MAX)\(\s*(?:\w+\.)?\w*_cents\w*\s*\)(?!\s*/\s*100)")
    bad = [sql for _, sql in _business_candidates() if raw.search(sql)]
    assert not bad, bad[:5]


def test_cents_aggregates_are_stated_in_dollars():
    import re

    cents_agg = re.compile(r"\b(SUM|AVG)\(\s*(?:\w+\.)?\w*_cents\w*\s*/\s*100")
    bad = []
    for question, sql in _business_candidates():
        if cents_agg.search(sql) and "dollar" not in question.lower():
            bad.append((question, sql))
    assert not bad, bad[:5]


def test_every_having_threshold_is_in_the_question():
    import re

    checked = 0
    for question, sql in _business_candidates():
        m = re.search(r"HAVING COUNT\(\*\) > (\d+)", sql)
        if m:
            checked += 1
            assert re.search(rf"\b{m.group(1)}\b", question), (question, sql)
    assert checked > 0
