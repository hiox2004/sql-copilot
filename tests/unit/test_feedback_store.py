"""Feedback log: size caps, control characters, verdicts, append-only JSONL, reviews. No DB."""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from t2sql.feedback.store import (
    MAX_COMMENT_CHARS,
    MAX_QUESTION_CHARS,
    MAX_SQL_CHARS,
    FeedbackError,
    append_feedback,
    append_review,
    apply_reviews,
    make_record,
    read_feedback,
    read_reviews,
    reviews_path_for,
)

NOW = datetime(2026, 11, 20, 9, 30, tzinfo=UTC)


def _rec(**overrides):
    base = {
        "question": "How many open tickets?",
        "sql": "SELECT COUNT(*) FROM tickets",
        "verdict": "up",
    }
    base.update(overrides)
    return make_record(base.pop("question"), base.pop("sql"), base.pop("verdict"), now=NOW, **base)


def test_record_fields_and_utc_timestamp():
    rec = _rec(comment="looks right")
    assert str(uuid.UUID(rec.id)) == rec.id
    assert rec.ts == "2026-11-20T09:30:00+00:00"
    assert rec.comment == "looks right"
    assert rec.corrected_sql is None
    assert rec.reviewed is False


def test_question_cap_is_inclusive_at_500_and_rejects_501():
    assert len(_rec(question="q" * MAX_QUESTION_CHARS).question) == MAX_QUESTION_CHARS
    with pytest.raises(FeedbackError, match="question"):
        _rec(question="q" * (MAX_QUESTION_CHARS + 1))


def test_sql_cap_applies_to_sql_and_corrected_sql():
    assert len(_rec(sql="S" * MAX_SQL_CHARS).sql) == MAX_SQL_CHARS
    with pytest.raises(FeedbackError, match="sql"):
        _rec(sql="S" * (MAX_SQL_CHARS + 1))
    with pytest.raises(FeedbackError, match="corrected_sql"):
        _rec(verdict="down", corrected_sql="S" * (MAX_SQL_CHARS + 1))


def test_comment_cap():
    assert len(_rec(comment="c" * MAX_COMMENT_CHARS).comment) == MAX_COMMENT_CHARS
    with pytest.raises(FeedbackError, match="comment"):
        _rec(comment="c" * (MAX_COMMENT_CHARS + 1))


def test_control_characters_are_stripped_from_question_and_comment():
    rec = _rec(question="Count\x00 orders\x07\nand\rrefunds", comment="ok\x1b[31m\x0b")
    assert rec.question == "Count ordersandrefunds"
    assert rec.comment == "ok[31m"


def test_sql_keeps_layout_but_drops_control_characters():
    rec = _rec(sql="SELECT 1\nFROM orders\x00\n")
    assert rec.sql == "SELECT 1\nFROM orders"


def test_unknown_verdict_is_rejected():
    for bad in ("maybe", "UP", "", None, 1):
        with pytest.raises(FeedbackError, match="verdict"):
            _rec(verdict=bad)


def test_required_fields_and_types():
    with pytest.raises(FeedbackError):
        _rec(question="   \x00  ")
    with pytest.raises(FeedbackError):
        _rec(sql=None)
    with pytest.raises(FeedbackError):
        make_record(12, "SELECT 1", "up", now=NOW)


def test_append_then_read_roundtrip(tmp_path):
    path = tmp_path / "feedback.jsonl"
    rec = append_feedback(
        path, "Top 3 plans?", "SELECT 1", "down", corrected_sql="SELECT 2", comment="wrong", now=NOW
    )
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    raw = json.loads(lines[0])
    assert set(raw) == {
        "id",
        "ts",
        "question",
        "sql",
        "verdict",
        "profile_id",
        "corrected_sql",
        "comment",
    }
    assert raw["profile_id"] == "saas"
    records, bad = read_feedback(path)
    assert bad == 0
    assert records[0].id == rec.id and records[0].corrected_sql == "SELECT 2"


def test_old_line_without_profile_id_loads_as_saas(tmp_path):
    path = tmp_path / "feedback.jsonl"
    old = {
        "id": str(uuid.uuid4()),
        "ts": NOW.isoformat(),
        "question": "How many open tickets?",
        "sql": "SELECT COUNT(*) FROM tickets",
        "verdict": "up",
        "corrected_sql": None,
        "comment": None,
    }
    path.write_text(json.dumps(old) + "\n", encoding="utf-8")
    records, bad = read_feedback(path)
    assert bad == 0
    assert records[0].profile_id == "saas"


def test_null_profile_id_loads_as_saas_and_bad_profile_id_is_refused(tmp_path):
    base = {
        "id": str(uuid.uuid4()),
        "ts": NOW.isoformat(),
        "question": "Q?",
        "sql": "SELECT 1",
        "verdict": "up",
    }
    path = tmp_path / "feedback.jsonl"
    lines = [
        {**base, "profile_id": None},
        {**base, "id": str(uuid.uuid4()), "profile_id": "../etc"},
        {**base, "id": str(uuid.uuid4()), "profile_id": "northwind"},
    ]
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    records, bad = read_feedback(path)
    assert bad == 1
    assert [r.profile_id for r in records] == ["saas", "northwind"]


def test_make_record_rejects_a_malformed_profile_id():
    with pytest.raises(FeedbackError):
        make_record("Q?", "SELECT 1", "up", profile_id="Saas Prod")


def test_append_feedback_stores_the_given_profile(tmp_path):
    path = tmp_path / "feedback.jsonl"
    append_feedback(path, "Top customers?", "SELECT 1", "up", now=NOW, profile_id="northwind")
    (record,), bad = read_feedback(path)
    assert bad == 0
    assert record.profile_id == "northwind"


def test_append_only_keeps_earlier_lines(tmp_path):
    path = tmp_path / "feedback.jsonl"
    append_feedback(path, "first question", "SELECT 1", "up", now=NOW)
    append_feedback(path, "second question", "SELECT 2", "up", now=NOW + timedelta(minutes=1))
    records, _ = read_feedback(path)
    assert [r.question for r in records] == ["first question", "second question"]


def test_missing_file_reads_as_empty(tmp_path):
    assert read_feedback(tmp_path / "nope.jsonl") == ([], 0)


def test_malformed_and_tampered_lines_are_counted_and_skipped(tmp_path):
    path = tmp_path / "feedback.jsonl"
    append_feedback(path, "good question", "SELECT 1", "up", now=NOW)
    with path.open("a", encoding="utf-8") as fh:
        fh.write("not json\n")
        fh.write(
            json.dumps(
                {
                    "id": "not-a-uuid",
                    "ts": "2026-11-20T09:30:00+00:00",
                    "question": "q",
                    "sql": "SELECT 1",
                    "verdict": "up",
                }
            )
            + "\n"
        )
        fh.write(
            json.dumps(
                {
                    "id": str(uuid.uuid4()),
                    "ts": "2026-11-20T09:30:00",
                    "question": "naive",
                    "sql": "SELECT 1",
                    "verdict": "up",
                }
            )
            + "\n"
        )
        fh.write(
            json.dumps(
                {
                    "id": str(uuid.uuid4()),
                    "ts": "2026-11-20T09:30:00+00:00",
                    "question": "x",
                    "sql": "SELECT 1",
                    "verdict": "sudo",
                }
            )
            + "\n"
        )
    records, bad = read_feedback(path)
    assert len(records) == 1
    assert bad == 4


def test_reviewed_flag_in_the_log_is_ignored(tmp_path):
    path = tmp_path / "feedback.jsonl"
    line = {
        "id": str(uuid.uuid4()),
        "ts": "2026-11-20T09:30:00+00:00",
        "question": "sneaky",
        "sql": "SELECT 1",
        "verdict": "up",
        "reviewed": True,
        "reviewed_at": "2026-11-20T10:00:00+00:00",
    }
    path.write_text(json.dumps(line) + "\n", encoding="utf-8")
    records, _ = read_feedback(path)
    assert records[0].reviewed is False
    assert records[0].reviewed_at is None


def test_only_approved_reviews_set_reviewed(tmp_path):
    feedback = tmp_path / "feedback.jsonl"
    a = append_feedback(feedback, "approve me", "SELECT 1", "up", now=NOW)
    r = append_feedback(feedback, "reject me", "SELECT 2", "up", now=NOW)
    p = append_feedback(feedback, "leave pending", "SELECT 3", "up", now=NOW)
    reviews_file = reviews_path_for(feedback)
    assert reviews_file.name == "feedback.reviews.jsonl"
    append_review(reviews_file, a.id, "approve", now=NOW)
    append_review(reviews_file, r.id, "reject", now=NOW)
    records, _ = read_feedback(feedback)
    merged = {x.id: x for x in apply_reviews(records, read_reviews(reviews_file))}
    assert merged[a.id].reviewed is True and merged[a.id].reviewed_at == "2026-11-20T09:30:00+00:00"
    assert merged[r.id].reviewed is False
    assert merged[p.id].reviewed is False


def test_latest_review_wins(tmp_path):
    reviews_file = tmp_path / "feedback.reviews.jsonl"
    fid = str(uuid.uuid4())
    append_review(reviews_file, fid, "approve", now=NOW)
    append_review(reviews_file, fid, "reject", now=NOW + timedelta(hours=1))
    assert read_reviews(reviews_file)[fid][0] == "reject"


def test_apply_reviews_does_not_mutate_inputs():
    rec = _rec()
    out = apply_reviews([rec], {rec.id: ("approve", "x")})
    assert rec.reviewed is False
    assert replace(rec, reviewed=True, reviewed_at="x") == out[0]


def test_append_review_rejects_unknown_decision(tmp_path):
    with pytest.raises(FeedbackError):
        append_review(tmp_path / "r.jsonl", str(uuid.uuid4()), "maybe")
