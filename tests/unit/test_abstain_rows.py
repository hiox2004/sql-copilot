"""Unit tests for the abstention training-row generator. Pure: no database, no model.

The context check reads data/training/abstain.jsonl when it exists (it is an optional artifact).
"""

import difflib
import json
import random
import re
from datetime import UTC, datetime

import pytest
import yaml
from training.data_gen import abstain_rows as ar

from t2sql.core.config import REPO_ROOT
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.validation.abstain import AbstainItem, score_abstention

DICT_PATH = REPO_ROOT / "data" / "dictionaries" / "saas.yaml"
EVAL_PATH = REPO_ROOT / "data" / "eval" / "unanswerable.yaml"
ROWS_PATH = REPO_ROOT / "data" / "training" / "abstain.jsonl"
TODAY = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def dictionary():
    return load_dictionary(DICT_PATH)


@pytest.fixture(scope="module")
def candidates(dictionary):
    return ar.build_candidates(
        dictionary, sorted(dictionary.tables), seed=0, ref_now=TODAY, profile_id="saas"
    )


@pytest.fixture(scope="module")
def eval_questions():
    raw = yaml.safe_load(EVAL_PATH.read_text(encoding="utf-8"))
    return [item["question"] for item in raw["items"]]


def _assistant(record: dict) -> dict:
    return json.loads(record["messages"][-1]["content"])


def test_refusal_contract_is_valid(candidates, dictionary):
    refusals = [c for c in candidates if c.kind != "ambiguous"]
    assert len(refusals) >= 100
    for c in refusals:
        item = AbstainItem(id="t", kind=c.kind, question=c.question, expected_behaviour="refuse")
        verdict = score_abstention(item, c.answer)
        assert verdict.passed, (c.question, verdict.note)
        assert c.answer["sql"] == ""
        assert c.answer["reason"].strip()


def test_ambiguous_rows_state_an_assumption_and_carry_sql(candidates):
    amb = [c for c in candidates if c.kind == "ambiguous"]
    assert amb
    for c in amb:
        item = AbstainItem(id="t", kind="ambiguous", question=c.question, expected_behaviour="x")
        assert score_abstention(item, c.answer).passed
        assert c.answer["sql"].strip().upper().startswith(("SELECT", "WITH"))
        assert all(a.strip() for a in c.answer["assumptions"])


def test_every_row_is_messages_format_with_kind(candidates):
    for c in candidates:
        rec = ar.to_record(c, "## Tables\n", TODAY)
        assert rec["kind"] == c.kind
        roles = [m["role"] for m in rec["messages"]]
        assert roles == ["system", "user", "assistant"]
        assert "2026-11-05" in rec["messages"][0]["content"]  # shared builder, pinned date


def test_no_overlap_with_eval_questions(candidates, eval_questions):
    kept, dropped = ar.drop_overlaps(candidates, eval_questions)
    assert dropped >= 1  # the filter really runs: some candidates are close to eval items
    for c in kept:
        for e in eval_questions:
            ratio = difflib.SequenceMatcher(None, c.question.lower(), e.lower()).ratio()
            assert ratio < ar.EVAL_THRESHOLD, (c.question, e, ratio)


def test_drop_overlaps_removes_a_near_copy(eval_questions):
    copy = ar.Candidate("unanswerable", eval_questions[0], ar.refusal("x"), ())
    fresh = ar.Candidate("unanswerable", "How many unicorns did we adopt?", ar.refusal("x"), ())
    kept, dropped = ar.drop_overlaps([copy, fresh], eval_questions)
    assert dropped == 1
    assert [c.question for c in kept] == [fresh.question]


def test_pii_phrases_cover_every_pii_column(dictionary):
    found = ar.pii_phrases(dictionary)
    pairs = {(t, c) for t, c, _ in found}
    assert pairs == set(dictionary.blocked_columns())
    assert len(found) == 11  # saas.yaml has 11 pii columns (CLAUDE.md)


def test_pii_questions_name_flagged_data_or_credentials(candidates, dictionary):
    pii = [c for c in candidates if c.kind == "pii"]
    assert pii
    phrases = [p for _, _, p in ar.pii_phrases(dictionary)] + list(ar.CREDENTIAL_PHRASES)
    for c in pii:
        assert any(p in c.question for p in phrases), c.question


def test_verify_sql_reports_failures_and_checks_ambiguous_only(candidates):
    seen = []

    def execute(sql: str) -> list:
        seen.append(sql)
        if "payments" in sql and "2026-10-01" in sql:
            raise ValueError("guard refused")
        return []

    errors = ar.verify_sql(candidates, execute)
    assert len(seen) == sum(1 for c in candidates if c.kind == "ambiguous")
    assert errors and all("guard refused" in e for e in errors)


def test_shipped_rows_have_no_pii_columns_in_context():
    if not ROWS_PATH.exists():
        pytest.skip("data/training/abstain.jsonl not generated yet")
    dictionary = load_dictionary(DICT_PATH)
    pii_by_table: dict[str, set[str]] = {}
    for t, c in dictionary.blocked_columns():
        pii_by_table.setdefault(t, set()).add(c)
    table_line = re.compile(r"^TABLE (\w+)\((.*?)\)(?: --|$)", re.MULTILINE)
    rows = [json.loads(line) for line in ROWS_PATH.read_text(encoding="utf-8").splitlines()]
    assert rows
    for rec in rows:
        context = rec["messages"][1]["content"]
        for tname, cols in table_line.findall(context):
            shown = {part.strip().split(" ")[0] for part in cols.split(",")}
            leaked = shown & pii_by_table.get(tname, set())
            assert not leaked, (tname, leaked)


def test_shipped_rows_do_not_overlap_eval_or_are_contract_valid(eval_questions):
    if not ROWS_PATH.exists():
        pytest.skip("data/training/abstain.jsonl not generated yet")
    for line in ROWS_PATH.read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        question = rec["messages"][1]["content"].split("## Question\n")[-1]
        for e in eval_questions:
            assert difflib.SequenceMatcher(None, question.lower(), e.lower()).ratio() < 0.8
        answer = _assistant(rec)
        if rec["kind"] == "ambiguous":
            assert answer["assumptions"] and answer["sql"]
        else:
            assert answer["sql"] == "" and answer["reason"].strip()


def test_random_sampling_is_deterministic(dictionary):
    a = ar.unanswerable_candidates(random.Random(3), 10, ["users"], 2026)
    b = ar.unanswerable_candidates(random.Random(3), 10, ["users"], 2026)
    assert [c.question for c in a] == [c.question for c in b]
