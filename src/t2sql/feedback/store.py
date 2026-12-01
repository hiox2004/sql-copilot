"""Append-only JSONL feedback log, plus a separate append-only reviews file.

Two files, deliberately separate:
  - feedback.jsonl           written by the API (via `append_feedback`). Holds what users said.
  - feedback.reviews.jsonl   written ONLY by scripts/promote_feedback.py --review. Holds what a
                             human approved. A `reviewed` field inside the feedback log is ignored
                             on read, so nothing a user (or a crafted line) writes can self-approve.

Writes take a lock file (O_CREAT | O_EXCL, works on Windows and POSIX) and append one line with a
single os.write loop, so concurrent appends never interleave.
"""

from __future__ import annotations

import json
import os
import time
import unicodedata
import uuid
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from t2sql.core.config import DEFAULT_PROFILE_ID, PROFILE_ID_PATTERN, REPO_ROOT

DEFAULT_FEEDBACK_PATH = REPO_ROOT / "data" / "feedback" / "feedback.jsonl"

MAX_QUESTION_CHARS = 500
MAX_SQL_CHARS = 4000
MAX_COMMENT_CHARS = 500
VERDICTS = frozenset({"up", "down"})
REVIEW_DECISIONS = frozenset({"approve", "reject"})

LOCK_TIMEOUT_S = 5.0
STALE_LOCK_S = 30.0


class FeedbackError(ValueError):
    """Input refused: wrong type, unknown verdict, over a size cap, or an empty required field."""


@dataclass(frozen=True)
class FeedbackRecord:
    id: str
    ts: str
    question: str
    sql: str
    verdict: str
    # The database profile the answer came from (data/profiles/<id>.yaml). Lines written before
    # this field existed load as the saas profile.
    profile_id: str = DEFAULT_PROFILE_ID
    corrected_sql: str | None = None
    comment: str | None = None
    # Never read from the feedback log. Set only by `apply_reviews` from the reviews file.
    reviewed: bool = False
    reviewed_at: str | None = None


def clean_text(
    value: Any, *, field: str, max_chars: int, required: bool, keep_layout: bool
) -> str | None:
    """Strip control characters, trim, and enforce the size cap.

    `keep_layout` keeps tab, newline and carriage return (SQL needs them); otherwise every control
    character is removed, which also flattens a question or comment to a single line.
    """
    if value is None:
        if required:
            raise FeedbackError(f"{field} is required")
        return None
    if not isinstance(value, str):
        raise FeedbackError(f"{field} must be a string")
    kept = []
    for ch in value:
        if unicodedata.category(ch) == "Cc" and not (keep_layout and ch in "\t\n\r"):
            continue
        kept.append(ch)
    text = "".join(kept).strip()
    if not text:
        if required:
            raise FeedbackError(f"{field} is empty")
        return None
    if len(text) > max_chars:
        raise FeedbackError(f"{field} is {len(text)} characters; the cap is {max_chars}")
    return text


def _now_iso(now: datetime | None = None) -> str:
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        raise FeedbackError("timestamps must be timezone-aware")
    return moment.astimezone(UTC).replace(microsecond=0).isoformat()


def make_record(
    question: Any,
    sql: Any,
    verdict: Any,
    corrected_sql: Any = None,
    comment: Any = None,
    *,
    now: datetime | None = None,
    record_id: str | None = None,
    profile_id: str | None = None,
) -> FeedbackRecord:
    """Validate and clean one feedback item. Raises FeedbackError on anything out of rules."""
    if not isinstance(verdict, str) or verdict not in VERDICTS:
        raise FeedbackError(f"verdict must be one of {sorted(VERDICTS)}")
    rid = record_id or str(uuid.uuid4())
    try:
        rid = str(uuid.UUID(rid))
    except (ValueError, AttributeError, TypeError) as exc:
        raise FeedbackError("id must be a UUID") from exc
    pid = DEFAULT_PROFILE_ID if profile_id is None else profile_id
    if not isinstance(pid, str) or not PROFILE_ID_PATTERN.fullmatch(pid):
        raise FeedbackError("profile_id must be a profile name such as 'saas'")
    return FeedbackRecord(
        id=rid,
        ts=_now_iso(now),
        question=clean_text(
            question,
            field="question",
            max_chars=MAX_QUESTION_CHARS,
            required=True,
            keep_layout=False,
        ),  # type: ignore[arg-type]
        sql=clean_text(sql, field="sql", max_chars=MAX_SQL_CHARS, required=True, keep_layout=True),  # type: ignore[arg-type]
        verdict=verdict,
        profile_id=pid,
        corrected_sql=clean_text(
            corrected_sql,
            field="corrected_sql",
            max_chars=MAX_SQL_CHARS,
            required=False,
            keep_layout=True,
        ),
        comment=clean_text(
            comment, field="comment", max_chars=MAX_COMMENT_CHARS, required=False, keep_layout=False
        ),
    )


def _to_json_line(record: FeedbackRecord) -> str:
    payload = {
        "id": record.id,
        "ts": record.ts,
        "question": record.question,
        "sql": record.sql,
        "verdict": record.verdict,
        "profile_id": record.profile_id,
        "corrected_sql": record.corrected_sql,
        "comment": record.comment,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _from_dict(raw: Mapping[str, Any]) -> FeedbackRecord:
    """Re-validate a stored line. Unknown keys (including any 'reviewed') are ignored."""
    ts = raw.get("ts")
    if not isinstance(ts, str):
        raise FeedbackError("ts must be a string")
    try:
        parsed = datetime.fromisoformat(ts)
    except ValueError as exc:
        raise FeedbackError("ts is not ISO 8601") from exc
    rec = make_record(
        raw.get("question"),
        raw.get("sql"),
        raw.get("verdict"),
        raw.get("corrected_sql"),
        raw.get("comment"),
        now=parsed,
        record_id=raw.get("id"),
        profile_id=raw.get("profile_id"),  # missing (older lines) or null: the saas profile
    )
    return replace(rec, ts=_now_iso(parsed))


def lock_path_for(path: Path) -> Path:
    return path.with_name(path.name + ".lock")


@contextmanager
def file_lock(path: Path, timeout: float = LOCK_TIMEOUT_S):
    """Exclusive lock: O_CREAT|O_EXCL on `<path>.lock`, reclaiming locks older than STALE_LOCK_S."""
    lock = lock_path_for(path)
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > STALE_LOCK_S:
                    lock.unlink()
                    continue
            except FileNotFoundError:
                continue
            if time.monotonic() > deadline:
                raise FeedbackError(f"{path.name} is locked by another writer; try again") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        os.close(fd)
        try:
            lock.unlink()
        except FileNotFoundError:
            pass


def append_lines(path: Path, lines: Iterable[str]) -> int:
    """Append JSON lines under one lock, in one write sequence. Returns the number written."""
    blobs = []
    for line in lines:
        if "\n" in line or "\r" in line:
            raise FeedbackError("a JSONL line may not contain raw newlines")
        blobs.append((line + "\n").encode("utf-8"))
    if not blobs:
        return 0
    data = b"".join(blobs)
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    with file_lock(path):
        fd = os.open(path, flags, 0o644)
        try:
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                view = view[written:]
        finally:
            os.close(fd)
    return len(blobs)


def append_line(path: Path, line: str) -> None:
    append_lines(path, [line])


def append_feedback(
    path: Path,
    question: Any,
    sql: Any,
    verdict: Any,
    corrected_sql: Any = None,
    comment: Any = None,
    *,
    now: datetime | None = None,
    record_id: str | None = None,
    profile_id: str | None = None,
) -> FeedbackRecord:
    record = make_record(
        question,
        sql,
        verdict,
        corrected_sql,
        comment,
        now=now,
        record_id=record_id,
        profile_id=profile_id,
    )
    append_line(path, _to_json_line(record))
    return record


def read_feedback(path: Path) -> tuple[list[FeedbackRecord], int]:
    """Return (valid records in file order, number of lines that were refused)."""
    if not path.exists():
        return [], 0
    records: list[FeedbackRecord] = []
    bad = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
            if not isinstance(raw, dict):
                raise FeedbackError("line is not an object")
            records.append(_from_dict(raw))
        except (json.JSONDecodeError, FeedbackError):
            bad += 1
    return records, bad


def reviews_path_for(feedback_path: Path) -> Path:
    return feedback_path.with_name(feedback_path.stem + ".reviews.jsonl")


def append_review(
    reviews_path: Path, feedback_id: str, decision: str, *, now: datetime | None = None
) -> dict[str, str]:
    if decision not in REVIEW_DECISIONS:
        raise FeedbackError(f"decision must be one of {sorted(REVIEW_DECISIONS)}")
    entry = {
        "feedback_id": str(uuid.UUID(feedback_id)),
        "decision": decision,
        "reviewed_at": _now_iso(now),
    }
    append_line(reviews_path, json.dumps(entry, separators=(",", ":")))
    return entry


def read_reviews(reviews_path: Path) -> dict[str, tuple[str, str]]:
    """feedback id -> (decision, reviewed_at). The latest line for an id wins."""
    out: dict[str, tuple[str, str]] = {}
    if not reviews_path.exists():
        return out
    for line in reviews_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
            fid = str(uuid.UUID(str(raw["feedback_id"])))
            if raw.get("decision") in REVIEW_DECISIONS:
                out[fid] = (raw["decision"], str(raw.get("reviewed_at", "")))
        except (json.JSONDecodeError, KeyError, ValueError, TypeError):
            continue
    return out


def apply_reviews(
    records: Iterable[FeedbackRecord], reviews: Mapping[str, tuple[str, str]]
) -> list[FeedbackRecord]:
    """Set `reviewed` only where a human approved. Rejected or unseen records stay unreviewed."""
    out: list[FeedbackRecord] = []
    for rec in records:
        decision = reviews.get(rec.id)
        if decision and decision[0] == "approve":
            out.append(replace(rec, reviewed=True, reviewed_at=decision[1]))
        else:
            out.append(replace(rec, reviewed=False, reviewed_at=None))
    return out
