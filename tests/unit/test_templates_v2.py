"""Join coverage, alias variety and per-template cap of the schema-driven generator (v2)."""

import importlib.util
import pathlib
import re
from collections import Counter

import pytest

from t2sql.core.schema_models import ColumnInfo, ForeignKey, SchemaInfo, TableInfo

_p = pathlib.Path(__file__).parents[2] / "training" / "data_gen" / "templates.py"
_spec = importlib.util.spec_from_file_location("data_gen_templates_v2", _p)
tpl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tpl)


def col(name, typ="text", enum=(), nullable=True):
    return ColumnInfo(name, typ, nullable, tuple(enum))


SCHEMA = SchemaInfo(
    (
        TableInfo(
            "organizations",
            (col("id", "integer", nullable=False), col("name"), col("plan", enum=("free", "pro"))),
            ("id",),
        ),
        TableInfo(
            "support_tickets",
            (
                col("id", "integer", nullable=False),
                col("org_id", "integer"),
                col("status", enum=("open", "pending", "closed")),
                col("created_at", "timestamp with time zone"),
            ),
            ("id",),
            (ForeignKey(("org_id",), "organizations", ("id",)),),
        ),
        TableInfo(
            "csat_surveys",
            (
                col("id", "integer", nullable=False),
                col("ticket_id", "integer"),
                col("score", "integer"),
            ),
            ("id",),
            (ForeignKey(("ticket_id",), "support_tickets", ("id",)),),
        ),
        TableInfo(
            "payments",
            (
                col("id", "integer", nullable=False),
                col("org_id", "integer"),
                col("status", enum=("succeeded", "failed")),
                col("amount_cents", "integer"),
                col("paid_at", "timestamp with time zone"),
            ),
            ("id",),
            (ForeignKey(("org_id",), "organizations", ("id",)),),
        ),
    )
)

JOIN_PATTERNS = {
    "join_top_n", "join_agg", "join_filter_parent", "join_having", "join_left_anti",
    "join_distinct", "join_chain_count", "join_chain_sum", "join_chain_distinct",
    "join_chain_filter", "join_time_window",
}  # fmt: skip


@pytest.fixture(scope="module")
def cands():
    return tpl.generate_all(SCHEMA, None, seed=0)


def test_no_markers_left(cands):
    for c in cands:
        assert not re.search(r"<[ncvpga]>", c.sql), c.sql
        assert not re.search(r"<[ncvpga]>", c.question), c.question


def test_new_join_patterns_present(cands):
    assert JOIN_PATTERNS <= {c.pattern for c in cands}


def test_alias_share_below_30_percent(cands):
    n = len(cands)
    as_n = sum(1 for c in cands if re.search(r"\bAS n\b", c.sql))
    order_n = sum(1 for c in cands if re.search(r"ORDER BY n DESC", c.sql))
    assert as_n / n < 0.30
    assert order_n / n < 0.30
    names = Counter(a for c in cands for a in set(re.findall(r"\bAS (\w+)\b", c.sql)))
    for name, count in names.items():
        assert count / n < 0.30, (name, count / n)


def test_question_names_the_count_alias(cands):
    # A question that promises a column name must match the SQL alias it uses.
    for c in cands:
        if "Return the count as" in c.question:
            alias = c.question.rsplit("as ", 1)[1].rstrip(".")
            assert f"AS {alias}" in c.sql, (c.question, c.sql)


def test_deterministic_per_seed(cands):
    assert tpl.generate_all(SCHEMA, None, seed=0) == cands


def test_row_cap_only_for_single_table(cands):
    assert tpl.SINGLE_TABLE_TEMPLATE_CAP == 25
    for c in cands:
        cap = tpl.template_row_cap(c)
        if len(set(c.tables)) == 1:
            assert cap == 25
        else:
            assert cap is None


def test_join_share_counts(cands):
    """Join shares of the fake schema: a regression floor, not a target."""
    joins = [c for c in cands if len(set(c.tables)) > 1]
    two_plus = [c for c in cands if len(set(c.tables)) > 2]
    assert len(joins) / len(cands) > 0.10
    assert len(two_plus) >= 6


def test_no_golden_twins(cands):
    """No generated SQL is a near-copy (difflib > 0.9) of a golden item."""
    for c in cands:
        assert not tpl.is_golden_twin(c.sql), c.sql


@pytest.mark.integration
def test_live_schema_joins_verified_and_idioms():
    """Live schema: >= 600 distinct join SQL, all pass guard_sql + run_guarded, shares hold."""
    import psycopg

    from t2sql.core.config import REPO_ROOT, Settings
    from t2sql.core.profile import load_profile
    from t2sql.dialects import get_dialect
    from t2sql.retrieval.dictionary import load_dictionary
    from t2sql.validation.executor import run_guarded
    from t2sql.validation.guard import guard_sql

    settings = Settings.from_env()
    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    dialect = get_dialect(profile.dialect)
    known = set(dictionary.tables)
    norm = lambda q: " ".join(q.lower().split())  # noqa: E731
    with psycopg.connect(settings.ro_dsn) as conn:
        schema = dialect.introspect(conn, profile.schema_name)
        cands = tpl.generate_all(schema, dictionary, seed=0)
        n = len(cands)
        joins = [c for c in cands if len(set(c.tables)) > 1]
        distinct = {norm(c.sql): c for c in joins}
        assert len(distinct) >= 600
        assert sum(1 for c in cands if len(set(c.tables)) > 2) / n >= 0.12
        assert sum(1 for c in cands if re.search(r"ORDER BY \S+ DESC", c.sql)) / n < 0.20
        skels = Counter(tpl.skeleton(c.sql) for c in cands)
        assert len(skels) >= 400
        assert max(skels.values()) <= 25
        assert sum(1 for c in joins if c.pattern == "chain_two_filters") / len(joins) <= 0.15
        empty = 0
        for c in distinct.values():
            safe = guard_sql(
                c.sql,
                dialect=dialect,
                allowed_tables=known,
                blocked_columns=dictionary.blocked_columns(),
            )
            if not run_guarded(conn, safe.sql).rows:
                empty += 1
        # The build verifier drops empty results; the generator may still emit a few.
        assert empty / len(distinct) < 0.10


def test_skeleton_cap_and_no_repeated_group_by(cands):
    skels = Counter(tpl.skeleton(c.sql) for c in cands)
    assert max(skels.values()) <= 25
    assert not any(re.search(r"GROUP BY (\S+), \1\b", c.sql) for c in cands)


def test_no_bad_article_or_plural(cands):
    for c in cands:
        assert not re.search(r"\ba [aeiou]", c.question) or "a unit" in c.question, c.question
        assert not re.search(r"\bPer [a-z]+s,", c.question), c.question
