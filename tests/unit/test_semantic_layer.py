"""The semantic copy of the dictionary and profile must match the raw one plus the five views."""

from t2sql.core.config import REPO_ROOT
from t2sql.core.profile import load_profile
from t2sql.retrieval.dictionary import load_dictionary

VIEWS = {"v_revenue", "v_mrr", "v_customers", "v_churn_events", "v_ticket_resolution"}
RAW_TABLES_WITH_NEW_HINT = {"payments", "orders", "invoices", "subscriptions"}
HINT = "Prefer v_revenue/v_mrr/v_customers for revenue, MRR and customer questions."


def _dicts():
    raw = load_dictionary(REPO_ROOT / "data" / "dictionaries" / "saas.yaml")
    sem = load_dictionary(REPO_ROOT / "data" / "dictionaries" / "saas_sem.yaml")
    return raw, sem


def test_sem_dictionary_is_raw_plus_the_five_views():
    raw, sem = _dicts()
    assert set(sem.tables) == set(raw.tables) | VIEWS
    assert sem.metrics == raw.metrics
    assert sem.global_rules == raw.global_rules


def test_only_the_four_money_tables_point_to_the_views():
    raw, sem = _dicts()
    for name in set(raw.tables):
        if name in RAW_TABLES_WITH_NEW_HINT:
            assert HINT in sem.tables[name].description
            plain = sem.tables[name].description.replace(" " + HINT, "")
            assert plain == raw.tables[name].description
        else:
            assert sem.tables[name] == raw.tables[name]


def test_views_carry_no_pii_columns():
    raw, sem = _dicts()
    pii = {column for _, column in raw.blocked_columns()}
    for view in VIEWS:
        columns = set(sem.tables[view].columns)
        assert not columns & pii, f"{view} exposes {columns & pii}"
        assert all(not c.pii for c in sem.tables[view].columns.values())


def test_sem_profile_reads_views_and_saas_profile_does_not():
    sem = load_profile(REPO_ROOT / "data" / "profiles" / "saas_sem.yaml")
    raw = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    assert sem.dictionary == "data/dictionaries/saas_sem.yaml"
    assert sem.include_views is True
    assert raw.include_views is False
