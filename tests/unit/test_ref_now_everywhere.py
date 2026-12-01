"""The reference date ("today") comes from the database profile, not a constant (entry 043).

Two kinds of check:
- saas output is byte-identical to before the change: the digests below were taken from the
  unchanged code (scratchpad capture, 2026-12-01) and must not move;
- another profile (northwind, date 1998-05-07) gets its own date everywhere it matters.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

import pytest
from training.data_gen import abstain_rows as ar
from training.data_gen import assumptions as A
from training.data_gen import verbalize as V
from training.data_gen.profile_args import (
    add_profile_argument,
    load_active_profile,
    pinned_now_sql,
    pinned_now_text,
)

from t2sql.core.config import REPO_ROOT
from t2sql.feedback import promote as promote_mod
from t2sql.retrieval.dictionary import load_dictionary

SAAS_REF = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
NW_REF = datetime(1998, 5, 7, 0, 0, tzinfo=UTC)

# Digests of the saas outputs before the change (sha256 of json.dumps(v, sort_keys=True)).
SAAS_DIGESTS = {
    "assumptions": "ca560f10c9888884169532f9607667de827509dbee948f5ce236ecebe3d5b67b",
    "with_assumptions": "da53a756fb16c83cae2d970322b3f9d3403698e74f75dcc378ad9546a66d8e30",
    "sql_facts": "de7d08c348b4f4be9b2369c8689abfe74cb6e2a7e8f33a52ddaa7c33385f760e",
    "abstain_cands": "2da041cdcd31f84c16bb09f2eb5e92d40eda54d8aea8a08838f668d5da4a112a",
    "abstain_records": "a410b07fcac798b3f039a0eae2abda991fa959e7115c41ac6720430dfdd4713f",
    "abstain_with_assumptions": "04145a42923ba52254d89241e7b41e2db52d249efe1602cf5a6f0dbe8ab2b3e7",
    "promote_system_text": "834d6b046ab589339dc0875e7201ee7797f335ef7b69fbc85f0dccd84125c68f",
}

SQLS = [
    "SELECT COUNT(*) FROM payments WHERE paid_at >= "
    "TIMESTAMPTZ '2026-11-05 12:00:00+00' - INTERVAL '7 days'",
    "SELECT SUM(amount_cents) / 100.0 AS revenue_usd FROM payments "
    "WHERE status = 'succeeded' AND paid_at >= TIMESTAMPTZ '2026-11-01 00:00:00+00' "
    "AND paid_at < TIMESTAMPTZ '2026-12-01 00:00:00+00'",
    "SELECT DATE_TRUNC('month', CURRENT_TIMESTAMP) AS m, COUNT(*) FROM orders GROUP BY 1",
    "SELECT COUNT(*) FROM orders WHERE order_date > NOW() - INTERVAL '30 days'",
    "SELECT COUNT(DISTINCT org_id) FROM subscriptions WHERE status = 'canceled' "
    "AND canceled_at > TIMESTAMPTZ '2026-11-05 12:00:00+00' - make_interval(days => 30)",
    "SELECT COUNT(*) FROM support_tickets WHERE status IN ('open','pending')",
    "SELECT COUNT(*) FROM users WHERE last_login_at >= CURRENT_DATE - INTERVAL '7 days'",
]


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


@pytest.fixture(scope="module")
def saas_dict():
    return load_dictionary(REPO_ROOT / "data" / "dictionaries" / "saas.yaml")


@pytest.fixture(scope="module")
def saas_outputs(saas_dict):
    out = {}
    out["assumptions"] = [A.assumptions_for(s, "q", saas_dict, SAAS_REF) for s in SQLS]
    rows = [
        {
            "messages": [
                {"role": "system", "content": "s"},
                {"role": "user", "content": "x\n\n## Question\nWhat is revenue this month?"},
                {
                    "role": "assistant",
                    "content": json.dumps({"sql": s, "assumptions": []}),
                },
            ]
        }
        for s in SQLS
    ]
    out["with_assumptions"] = [A.with_assumptions(r, saas_dict, SAAS_REF) for r in rows]
    out["sql_facts"] = [V.sql_facts(s, ref_now=SAAS_REF) for s in SQLS]
    cands = ar.build_candidates(
        saas_dict, sorted(saas_dict.tables), seed=0, ref_now=SAAS_REF, profile_id="saas"
    )
    out["abstain_cands"] = [[c.kind, c.question, c.answer, list(c.tables)] for c in cands]
    out["abstain_records"] = [ar.to_record(c, "## Tables\n", SAAS_REF) for c in cands]
    out["abstain_with_assumptions"] = [
        A.with_assumptions(r, saas_dict, SAAS_REF)
        for r in out["abstain_records"]
        if r["kind"] == "ambiguous"
    ]
    out["promote_system_text"] = promote_mod.system_text(SAAS_REF)
    return out


@pytest.mark.parametrize("name", sorted(SAAS_DIGESTS))
def test_saas_output_is_byte_identical_to_before(saas_outputs, name):
    assert _digest(saas_outputs[name]) == SAAS_DIGESTS[name], name


def test_saas_prompt_text_and_dates_are_unchanged(saas_outputs):
    text = saas_outputs["promote_system_text"]
    assert "Today is 2026-11-05 12:00 UTC." in text
    assert "TIMESTAMPTZ '2026-11-05 12:00:00+00'" in text
    assert pinned_now_text(SAAS_REF) == "2026-11-05 12:00 UTC"
    assert pinned_now_sql(SAAS_REF) == "2026-11-05 12:00:00+00"


def test_default_promote_date_is_the_saas_pin_for_old_callers():
    assert promote_mod.system_text() == promote_mod.system_text(SAAS_REF)


def test_profiles_carry_their_own_dates():
    assert load_active_profile("saas").ref_now == SAAS_REF
    assert load_active_profile("northwind").ref_now == NW_REF


def test_unknown_or_bad_profile_ids_fail_with_a_clear_message():
    with pytest.raises(ValueError, match="no profile 'nope'"):
        load_active_profile("nope")
    with pytest.raises(ValueError, match="lower-case"):
        load_active_profile("../saas")


def test_profile_flag_defaults_to_saas():
    import argparse

    parser = argparse.ArgumentParser()
    add_profile_argument(parser)
    assert parser.parse_args([]).profile == "saas"
    assert parser.parse_args(["--profile", "northwind"]).profile == "northwind"


def test_northwind_sql_facts_use_the_northwind_date():
    sql = (
        "SELECT COUNT(*) AS n FROM orders "
        "WHERE order_date >= CURRENT_TIMESTAMP - INTERVAL '30 days'"
    )
    text = " ".join(V.sql_facts(sql, ref_now=NW_REF))
    assert "up to 1998-05-07 00:00 UTC" in text
    assert "2026" not in text


def test_northwind_gets_no_saas_ambiguous_rows(saas_dict):
    cands = ar.build_candidates(
        saas_dict, sorted(saas_dict.tables), seed=0, ref_now=NW_REF, profile_id="northwind"
    )
    assert not [c for c in cands if c.kind == "ambiguous"]
    unanswerable = [c for c in cands if c.kind == "unanswerable"]
    years = [c.question for c in unanswerable if "for 1998" in c.question]
    assert years, "the unanswerable frames should name the reference year"


def test_saas_ambiguous_items_follow_the_reference_month():
    items = ar._saas_ambiguous_items(NW_REF)
    texts = " ".join(i.assumption + " " + i.sql for i in items)
    assert "May 1998" in texts
    assert "'1998-05-01 00:00:00+00'" in texts
    assert "'1998-06-01 00:00:00+00'" in texts
    assert "'1998-04-01 00:00:00+00'" in texts
    assert "2026" not in texts


def test_promote_system_text_for_northwind_uses_its_date():
    text = promote_mod.system_text(NW_REF)
    assert "Today is 1998-05-07 00:00 UTC." in text
    assert "TIMESTAMPTZ '1998-05-07 00:00:00+00'" in text
    assert "2026" not in text
