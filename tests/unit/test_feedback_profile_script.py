"""scripts/promote_feedback.py groups feedback by profile_id (fakes only: no DB, no model).

The promote() call is replaced by a spy that records what it was given, so the test checks the
routing: each profile's records go with that profile's dictionary, dialect and reference date.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import sys
import types
from datetime import UTC, datetime
from pathlib import Path

import pytest

from t2sql.feedback.store import append_feedback, append_review, reviews_path_for

REPO = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 11, 20, 9, 30, tzinfo=UTC)
SAAS_REF = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
NORTHWIND_REF = datetime(1998, 5, 7, 0, 0, tzinfo=UTC)


def _load_script():
    spec = importlib.util.spec_from_file_location(
        "promote_feedback_under_test", REPO / "scripts" / "promote_feedback.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeSettings:
    @staticmethod
    def from_env():
        return types.SimpleNamespace(ro_dsn="dsn-for-tests")


def _fake_gold(profile_id, **_kwargs):
    """Fake held-out gold per profile: one item each for saas and northwind, none for others."""
    if profile_id in ("saas", "northwind"):
        return [types.SimpleNamespace(question=f"fake {profile_id} gold", sql="SELECT 1")]
    return None


@pytest.fixture
def script(monkeypatch):
    module = _load_script()
    fake_psycopg = types.SimpleNamespace(connect=lambda dsn: contextlib.nullcontext("CONN"))
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)
    monkeypatch.setattr(module, "Settings", _FakeSettings)
    monkeypatch.setattr(module, "heldout_gold_for", _fake_gold)
    return module


def _mixed_feedback(tmp_path):
    """Four approved items: saas (new line), saas (old line, no profile_id), northwind, ghost."""
    fb = tmp_path / "feedback.jsonl"
    ids = {}
    ids["saas"] = str(append_feedback(fb, "How many open tickets?", "SELECT 1", "up", now=NOW).id)
    ids["northwind"] = str(
        append_feedback(
            fb, "How many orders?", "SELECT 1", "up", now=NOW, profile_id="northwind"
        ).id
    )
    ids["ghost"] = str(
        append_feedback(fb, "How many ghosts?", "SELECT 1", "up", now=NOW, profile_id="ghost").id
    )
    old = {
        "id": "7b1f6c2e-2d5a-4a4e-9a51-0f0f0f0f0f0f",
        "ts": NOW.isoformat(),
        "question": "How many customers?",
        "sql": "SELECT 1",
        "verdict": "up",
    }
    with fb.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(old) + "\n")
    ids["old_saas"] = old["id"]
    reviews = reviews_path_for(fb)
    for fid in ids.values():
        append_review(reviews, fid, "approve", now=NOW)
    return fb, ids


def _spy(script, monkeypatch):
    calls = []

    def fake_promote(records, dictionary, dialect, run, golden, existing, ref_now):
        group = list(records)
        calls.append(
            {
                "ids": [r.id for r in group],
                "profiles": sorted({r.profile_id for r in group}),
                "ref_now": ref_now,
                "golden": len(golden),
            }
        )
        accepted = [{"messages": [], "meta": {"feedback_id": r.id}} for r in group]
        return accepted, []

    monkeypatch.setattr(script, "promote", fake_promote)
    return calls


def _run_cli(script, monkeypatch, fb):
    monkeypatch.setattr(sys, "argv", ["promote_feedback.py", "--promote", "--feedback", str(fb)])
    return script.main()


def test_each_profile_group_gets_its_own_reference_date(script, monkeypatch, tmp_path, capsys):
    fb, ids = _mixed_feedback(tmp_path)
    calls = _spy(script, monkeypatch)
    assert _run_cli(script, monkeypatch, fb) == 0

    by_profile = {c["profiles"][0]: c for c in calls}
    assert set(by_profile) == {"saas", "northwind"}
    assert by_profile["saas"]["ref_now"] == SAAS_REF
    assert by_profile["northwind"]["ref_now"] == NORTHWIND_REF
    # The saas group holds both the new line and the old line (missing profile_id -> saas).
    assert sorted(by_profile["saas"]["ids"]) == sorted([ids["saas"], ids["old_saas"]])
    assert by_profile["northwind"]["ids"] == [ids["northwind"]]
    # Each profile is checked against its own held-out gold, never the other profile's.
    assert by_profile["saas"]["golden"] == 1
    assert by_profile["northwind"]["golden"] == 1


def test_unknown_profile_is_refused_and_never_promoted(script, monkeypatch, tmp_path, capsys):
    fb, ids = _mixed_feedback(tmp_path)
    calls = _spy(script, monkeypatch)
    _run_cli(script, monkeypatch, fb)

    promoted = [fid for c in calls for fid in c["ids"]]
    assert ids["ghost"] not in promoted
    out = capsys.readouterr().out
    assert f"REJECTED {ids['ghost']} [ghost]: no profile data/profiles/ghost.yaml" in out


def test_mixed_file_dry_run_writes_nothing(script, monkeypatch, tmp_path, capsys):
    fb, _ids = _mixed_feedback(tmp_path)
    _spy(script, monkeypatch)
    written = []
    monkeypatch.setattr(script, "append_lines", lambda path, lines: written.append(path) or 0)
    _run_cli(script, monkeypatch, fb)
    assert written == []
    assert "[DRY RUN]" in capsys.readouterr().out


def test_examples_file_is_per_profile(script):
    assert script._examples_file("saas") == script.EXAMPLES_FEEDBACK
    other = script._examples_file("northwind")
    assert other != script.EXAMPLES_FEEDBACK
    assert other.name == "examples_feedback_northwind.jsonl"
