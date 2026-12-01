"""Feedback promotion checks each profile against its OWN held-out gold. Fakes only.

Gold here is fake text written into tmp_path. Nothing prints it; assertions use the rule reasons.
"""

from __future__ import annotations

import contextlib
import importlib.util
import sys
import types
import warnings
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from t2sql.dialects.postgres import PostgresDialect
from t2sql.feedback.heldout import HELD_OUT_GOLD_DIRS, heldout_gold_for
from t2sql.feedback.promote import promote, system_text, to_example_row
from t2sql.feedback.store import append_feedback, append_review, make_record, reviews_path_for

REPO = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 11, 20, 9, 30, tzinfo=UTC)
NW_REF = datetime(1998, 5, 7, 0, 0, tzinfo=UTC)
SAAS_REF = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)


class FakeDictionary:
    tables = {"orders": object(), "customers": object()}

    def blocked_columns(self):
        return frozenset()


class FakeRun:
    def __init__(self):
        self.calls: list[str] = []

    def __call__(self, sql):
        self.calls.append(sql)
        return ((3,),)


def _gold_dir(root: Path, rel: str, items: list[tuple[str, str]]) -> None:
    directory = root / rel
    directory.mkdir(parents=True)
    body = ["domain: fakedomain", "items:"]
    for n, (question, sql) in enumerate(items, start=1):
        body += [
            f"  - id: fk_{n:02d}",
            f"    template: fk_t{n:02d}",
            f'    question: "{question}"',
            f'    sql: "{sql}"',
            "    difficulty: easy",
        ]
    (directory / "gold.yaml").write_text("\n".join(body) + "\n", encoding="utf-8")


def _rec(question, sql="SELECT COUNT(*) AS n FROM orders", verdict="up"):
    rec = make_record(question, sql, verdict, None, None, now=NOW)
    return replace(rec, reviewed=True, reviewed_at="2026-11-20T10:00:00+00:00")


def _promote(records, gold, ref_now=NW_REF):
    run = FakeRun()
    rows, rejected = promote(
        records, FakeDictionary(), PostgresDialect(), run, gold, [], ref_now=ref_now
    )
    return rows, [reason for _, reason in rejected], run


def test_unmapped_profile_has_no_held_out_source(tmp_path):
    assert heldout_gold_for("ghost", root=tmp_path) is None
    assert heldout_gold_for("", root=tmp_path) is None


def test_mapping_covers_saas_siblings_and_northwind():
    saas_dirs = ("data/eval/golden", "data/eval/hard")
    assert HELD_OUT_GOLD_DIRS["saas"] == HELD_OUT_GOLD_DIRS["saas_sem"] == saas_dirs
    assert HELD_OUT_GOLD_DIRS["northwind"] == ("data/eval/northwind",)


def test_real_saas_gold_includes_the_hard_set_as_a_leak_guard():
    items = heldout_gold_for("saas")
    golden_only = heldout_gold_for("saas", mapping={"saas": ("data/eval/golden",)})
    hard_only = heldout_gold_for("saas", mapping={"saas": ("data/eval/hard",)})
    assert items is not None and hard_only and golden_only
    assert len(items) == len(golden_only) + len(hard_only)


def test_fake_profile_gold_is_loaded_from_its_mapped_directory(tmp_path):
    _gold_dir(tmp_path, "gold/fake", [("How many widgets are there today", "SELECT 1")])
    items = heldout_gold_for("fakeprofile", root=tmp_path, mapping={"fakeprofile": ("gold/fake",)})
    assert [i.question for i in items] == ["How many widgets are there today"]


def test_missing_mapped_directory_fails_loudly(tmp_path):
    with pytest.raises(FileNotFoundError):
        heldout_gold_for("fakeprofile", root=tmp_path, mapping={"fakeprofile": ("nowhere",)})


def test_question_equal_to_held_out_question_is_refused(tmp_path):
    _gold_dir(tmp_path, "gold/fake", [("How many orders did we take in 1997", "SELECT 9")])
    gold = heldout_gold_for("fakeprofile", root=tmp_path, mapping={"fakeprofile": ("gold/fake",)})
    rows, reasons, run = _promote(
        [_rec("how many orders did we take in 1997?")], gold, ref_now=NW_REF
    )
    assert rows == []
    assert reasons == ["question equals a golden question"]


def test_sql_near_duplicate_of_held_out_sql_is_refused(tmp_path):
    held_sql = "SELECT COUNT(*) AS order_count FROM orders WHERE order_date >= DATE '1997-01-01'"
    _gold_dir(tmp_path, "gold/fake", [("A totally different held out question", held_sql)])
    gold = heldout_gold_for("fakeprofile", root=tmp_path, mapping={"fakeprofile": ("gold/fake",)})
    rows, reasons, _ = _promote([_rec("Orders in 1997 please", sql=held_sql + " ")], gold)
    assert rows == []
    assert reasons == ["SQL is too similar to a golden SQL"]


def test_unrelated_feedback_passes_held_out_check(tmp_path):
    _gold_dir(tmp_path, "gold/fake", [("A held out question", "SELECT name FROM customers")])
    gold = heldout_gold_for("fakeprofile", root=tmp_path, mapping={"fakeprofile": ("gold/fake",)})
    rows, reasons, _ = _promote([_rec("How many orders are there")], gold)
    assert reasons == [] and len(rows) == 1


def test_held_out_gold_of_another_profile_does_not_block(tmp_path):
    # Saas gold must not refuse a Northwind question: each profile is checked against its own.
    _gold_dir(tmp_path, "gold/saas", [("How many orders did we take in 1997", "SELECT 9")])
    saas_gold = heldout_gold_for("saas", root=tmp_path, mapping={"saas": ("gold/saas",)})
    _gold_dir(tmp_path, "gold/nw", [("Unrelated northwind held out", "SELECT 8")])
    nw_gold = heldout_gold_for("northwind", root=tmp_path, mapping={"northwind": ("gold/nw",)})
    rows, reasons, _ = _promote([_rec("How many orders did we take in 1997?")], nw_gold)
    assert reasons == [] and len(rows) == 1
    rows, reasons, _ = _promote([_rec("How many orders did we take in 1997?")], saas_gold)
    assert reasons == ["question equals a golden question"]


def test_promoted_northwind_row_carries_northwind_date_and_no_saas_date():
    rows, reasons, _ = _promote([_rec("How many orders are there")], [], ref_now=NW_REF)
    assert reasons == []
    system = rows[0]["messages"][0]["content"]
    assert "Today is 1998-05-07 00:00 UTC." in system
    assert "2026" not in system


# ---- the script: each group gets its own held-out gold, unmapped profiles are refused ----


def _load_script():
    spec = importlib.util.spec_from_file_location(
        "promote_feedback_heldout_test", REPO / "scripts" / "promote_feedback.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def script(monkeypatch):
    module = _load_script()
    monkeypatch.setitem(
        sys.modules,
        "psycopg",
        types.SimpleNamespace(connect=lambda dsn: contextlib.nullcontext("CONN")),
    )
    monkeypatch.setattr(
        module,
        "Settings",
        types.SimpleNamespace(from_env=staticmethod(lambda: types.SimpleNamespace(ro_dsn="x"))),
    )
    fake_executor = types.ModuleType("t2sql.validation.executor")
    fake_executor.run_guarded = lambda conn, sql: types.SimpleNamespace(rows=[(3,)])
    monkeypatch.setitem(sys.modules, "t2sql.validation.executor", fake_executor)
    return module


def _two_profile_feedback(tmp_path):
    fb = tmp_path / "feedback.jsonl"
    nw = append_feedback(
        fb,
        "How many orders did we take in 1997?",
        "SELECT COUNT(*) FROM orders",
        "up",
        now=NOW,
        profile_id="northwind",
    )
    ok = append_feedback(
        fb,
        "How many orders are there in total",
        "SELECT COUNT(*) FROM orders",
        "up",
        now=NOW,
        profile_id="northwind",
    )
    reviews = reviews_path_for(fb)
    for rec in (nw, ok):
        append_review(reviews, str(rec.id), "approve", now=NOW)
    return fb, {"nw_dup": str(nw.id), "nw_ok": str(ok.id)}


def _run_cli(script, monkeypatch, fb, capsys):
    monkeypatch.setattr(sys, "argv", ["promote_feedback.py", "--promote", "--feedback", str(fb)])
    assert script.main() == 0
    return capsys.readouterr().out


def test_script_checks_northwind_against_northwind_gold_only(script, monkeypatch, tmp_path, capsys):
    seen = {}

    def fake_gold(profile_id, **_kwargs):
        seen[profile_id] = True
        if profile_id == "northwind":
            return [types.SimpleNamespace(question="How many orders did we take in 1997", sql="x")]
        return None

    monkeypatch.setattr(script, "heldout_gold_for", fake_gold)
    fb, ids = _two_profile_feedback(tmp_path)
    out = _run_cli(script, monkeypatch, fb, capsys)
    assert seen == {"northwind": True}
    assert f"REJECTED {ids['nw_dup']} [northwind]: question equals a golden question" in out
    assert f"ACCEPTED {ids['nw_ok']}" in out


def test_profile_without_held_out_source_is_refused_not_promoted(
    script, monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(script, "heldout_gold_for", lambda profile_id, **_kw: None)
    fb, ids = _two_profile_feedback(tmp_path)
    out = _run_cli(script, monkeypatch, fb, capsys)
    assert "ACCEPTED" not in out
    assert out.count("no held-out gold configured for profile northwind") == 2
    assert "[DRY RUN] 0 accepted, 2 rejected" in out


def test_real_northwind_gold_is_wired_in_without_printing_it():
    items = heldout_gold_for("northwind")
    assert items is not None and len(items) > 0


# ---- saas output stays byte-identical; the date is an explicit argument ----

SAAS_ROW_DIGEST = "c99d85d34614ee487c790246750be67c20acedee14f8153f9df9b41ac6e488bb"
SAAS_SYSTEM_DIGEST = "317706c552da28cd2d93ae2282a84e06d1f82537aeacf6e420c5fa2f2f325f3e"


def test_saas_example_row_and_system_text_are_byte_identical_to_before():
    import hashlib
    import json

    rec = make_record(
        "How many open tickets are there?",
        "SELECT COUNT(*) AS n FROM tickets",
        "up",
        None,
        None,
        now=NOW,
        record_id="11111111-2222-4333-8444-555555555555",
    )
    rec = replace(rec, reviewed=True, reviewed_at="2026-11-20T10:00:00+00:00")
    row = to_example_row(rec, "SELECT COUNT(*) AS n FROM tickets", SAAS_REF)
    assert hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest() == SAAS_ROW_DIGEST
    digest = hashlib.sha256(system_text(SAAS_REF).encode()).hexdigest()
    assert digest == SAAS_SYSTEM_DIGEST


def test_omitting_ref_now_warns_and_still_gives_the_saas_pin():
    with pytest.warns(DeprecationWarning):
        assert system_text() == system_text(SAAS_REF)
    rec = make_record("Open tickets?", "SELECT 1 FROM tickets", "up", None, None, now=NOW)
    rec = replace(rec, reviewed=True, reviewed_at="2026-11-20T10:00:00+00:00")
    with pytest.warns(DeprecationWarning):
        to_example_row(rec, "SELECT 1 FROM tickets")


def test_passing_ref_now_emits_no_warning():
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        system_text(NW_REF)
