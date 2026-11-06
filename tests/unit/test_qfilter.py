"""Unit tests for training/data_gen/qfilter.py (fakes only, no database, no model)."""

from __future__ import annotations

import json
from pathlib import Path

from training.data_gen import qfilter
from training.data_gen.qfilter import (
    GoldenGuard,
    clean,
    hard_reject,
    load_golden_questions,
    select_questions,
)

SQL_A = "SELECT COUNT(*) AS n FROM billing_events WHERE status = 'succeeded' AND amount_cents > 5"
SQL_B = "SELECT COUNT(*) AS n FROM invoice_lines WHERE status = 'succeeded' AND amount_cents > 5"
TABLES = ["billing_events"]
PII = ["email", "salary cents"]
NO_GOLDEN: list[str] = []
NO_LITERALS_SQL = "SELECT COUNT(*) AS n FROM leads"

Q_CENTRAL_1 = "How many succeeded billing events did we have last month over five dollars?"
Q_CENTRAL_2 = "How many succeeded billing events were there last month above five dollars?"
Q_OUTLIER = "Count the succeeded invoices from the previous quarter over five dollars"


def _row(sql: str, cands: list[tuple[str, str]], tables=None) -> dict:
    return {
        "sql": sql,
        "tables": TABLES if tables is None else tables,
        "pattern": "count",
        "candidates": [{"style": s, "question": q} for s, q in cands],
    }


def _select(rows, **kw):
    kw.setdefault("golden_questions", NO_GOLDEN)
    kw.setdefault("pii_phrases", PII)
    return select_questions(rows, **kw)


def _questions(kept):
    return [c["question"] for row in kept for c in row["candidates"]]


# --- clean -------------------------------------------------------------------------------


def test_clean_normalises_whitespace_quotes_markdown_and_numbering():
    assert clean('  1.  "How   many   orders  were  there?"  ') == "How many orders were there?"
    assert clean("- **How many orders?**") == "How many orders?"
    assert clean("Question: how many users are there.") == "how many users are there."
    assert clean("line one\nline two") == "line one line two"
    assert clean(None) == ""


def test_clean_keeps_trailing_punctuation():
    assert clean("What is the total revenue?!") == "What is the total revenue?!"


# --- hard rejects ------------------------------------------------------------------------


def test_reject_empty_and_length_bounds():
    assert hard_reject("", SQL_A, TABLES, PII) == "empty"
    assert hard_reject("two words", SQL_A, TABLES, PII) == "too_short"
    assert hard_reject(" ".join(["word"] * 61), SQL_A, TABLES, PII) == "too_long"
    assert hard_reject(" ".join(["word"] * 60), NO_LITERALS_SQL, TABLES, PII) is None


def test_reject_mojibake():
    assert hard_reject("How many customers did not pay? � here", SQL_A, [], []) == "mojibake"
    assert hard_reject("How many cafÃ© orders were there last week?", SQL_A, [], []) == "mojibake"


def test_reject_sql_keywords_as_words():
    for text in (
        "SELECT the orders for last month please",
        "How many orders FROM last month exist",
        "Count orders JOIN customers in March",
        "Show orders WHERE amount is large",
        "Show totals GROUP BY region for the year",
        "Show totals order by region for the year",
    ):
        assert hard_reject(text, SQL_A, TABLES, PII) == "sql_keyword", text
    # lowercase single words are normal English
    assert (
        hard_reject("Where do most of our customers live right now?", NO_LITERALS_SQL, [], [])
        is None
    )


def test_reject_snake_case_identifiers():
    text = "How many rows are in the amount_cents column for last month?"
    assert hard_reject(text, SQL_A, TABLES, PII) == "snake_case"


def test_plain_nouns_that_are_table_names_are_kept():
    text = "How many orders were placed last month?"
    assert hard_reject(text, "SELECT COUNT(*) FROM orders", ["orders"], []) is None
    assert (
        hard_reject("How many users signed up last month?", NO_LITERALS_SQL, ["users"], []) is None
    )


def test_underscored_table_name_verbatim_is_rejected():
    text = "List rows from support_tickets"
    assert hard_reject(text, SQL_A, ["support_tickets"], PII) == "snake_case"
    # all-caps underscored names have no lowercase letters, so snake_case does not fire
    text2 = "Count the LOGIN_EVENTS from last week"
    assert hard_reject(text2, SQL_A, ["login_events"], []) == "raw_table_name"


def test_quoted_table_name_is_rejected_even_if_plain_word():
    raw = "How many `orders` were placed last month?"
    cleaned = clean(raw)
    assert hard_reject(cleaned, SQL_A, ["orders"], [], raw=raw) == "raw_table_name"
    raw_dq = 'How many "orders" were placed last month?'
    assert hard_reject(clean(raw_dq), SQL_A, ["orders"], [], raw=raw_dq) == "raw_table_name"


def test_snake_case_needs_underscore_and_lowercase():
    assert hard_reject("Show ALL_CAPS_TOTAL values for last month", NO_LITERALS_SQL, [], []) is None
    assert (
        hard_reject("How many e-mail alerts were sent last month?", NO_LITERALS_SQL, [], []) is None
    )
    assert hard_reject("Show the amount_cents for last month", SQL_A, [], []) == "snake_case"


def test_reject_numbers_not_in_sql():
    text = "How many succeeded billing events over 500 dollars did we get in 2026?"
    assert hard_reject(text, SQL_A, TABLES, PII) == "number_not_in_sql"
    text_ok = "How many succeeded billing events over 5 cents did we get?"
    assert hard_reject(text_ok, SQL_A, TABLES, PII) is None


def test_reject_pii_phrase_and_common_pii_words():
    assert hard_reject("List the email address of every paying customer", SQL_A, [], PII) == (
        "pii_phrase"
    )
    assert hard_reject("What is the total salary cents paid?", SQL_A, [], PII) == "pii_phrase"
    assert hard_reject("Which users reset their password last week?", SQL_A, [], PII) == (
        "pii_phrase"
    )
    assert (
        hard_reject("How many customers signed up in the last week?", NO_LITERALS_SQL, [], PII)
        is None
    )


def test_pii_phrases_come_from_dictionary_pii_columns():
    phrases = qfilter.load_pii_phrases()
    assert "password" in phrases
    assert "email address" in phrases
    assert "email" not in phrases  # a bare one-word column name is not a rejection phrase


def test_bare_email_word_as_table_noun_is_kept():
    text = "How many leads have no email events attached to them?"
    assert hard_reject(text, NO_LITERALS_SQL, [], PII) is None
    assert hard_reject(text, NO_LITERALS_SQL, [], qfilter.load_pii_phrases()) is None


def test_email_address_of_every_user_is_rejected():
    text = "What is the email address of every user in the system?"
    assert hard_reject(text, NO_LITERALS_SQL, [], []) == "pii_phrase"
    assert hard_reject("List the email addresses of all users", NO_LITERALS_SQL, [], []) == (
        "pii_phrase"
    )
    assert hard_reject("Show the e-mail address of each user", NO_LITERALS_SQL, [], []) == (
        "pii_phrase"
    )


def test_minimum_is_three_words():
    assert hard_reject("Total support agents?", NO_LITERALS_SQL, [], []) is None
    assert hard_reject("Support agents?", NO_LITERALS_SQL, [], []) == "too_short"


def test_missing_pending_literal_is_rejected():
    sql = "SELECT COUNT(*) AS n FROM support_tickets WHERE status = 'pending'"
    assert hard_reject("How many support tickets are still open?", sql, [], []) == "missing_fact"
    assert hard_reject("How many support tickets are still pending?", sql, [], []) is None


def test_number_five_matches_word_five_and_digits():
    sql = "SELECT COUNT(*) AS n FROM orders WHERE amount_cents > 5"
    assert hard_reject("How many orders are over five cents?", sql, [], []) is None
    assert hard_reject("How many orders are over 5 cents?", sql, [], []) is None
    # '5' must not be satisfied by a larger number that contains it
    assert qfilter.fact_reject("How many orders are over 50 cents?", sql) == "missing_fact"


def test_iso_date_is_covered_by_month_name():
    sql = (
        "SELECT COUNT(*) AS n FROM orders WHERE created_at >= TIMESTAMPTZ '2026-11-01 00:00:00+00'"
    )
    assert hard_reject("How many orders were placed in November?", sql, [], []) is None
    assert hard_reject("How many orders were placed this month?", sql, [], []) == "missing_fact"


def test_limit_value_must_be_stated():
    sql = "SELECT name FROM products ORDER BY name LIMIT 10"
    assert hard_reject("List the top 10 products by name", sql, [], []) is None
    assert hard_reject("List the top ten products by name", sql, [], []) is None
    assert hard_reject("List the products by name", sql, [], []) == "missing_fact"


def test_string_literal_with_underscore_matches_spaced_words():
    sql = "SELECT COUNT(*) AS n FROM subscriptions WHERE status = 'past_due'"
    assert hard_reject("How many subscriptions are past due?", sql, [], []) is None


def test_row_facts_list_must_state_literal_and_limit_values():
    sql = "SELECT COUNT(*) AS n FROM support_tickets WHERE status = 'pending'"
    facts = [{"kind": "literal", "value": "pending"}]
    assert hard_reject("How many support tickets are open?", sql, [], [], facts=facts) == (
        "missing_fact"
    )
    assert hard_reject("How many support tickets are pending?", sql, [], [], facts=facts) is None
    # non-gated kinds are not required to appear
    window = [{"kind": "window", "value": "last month"}]
    assert hard_reject("How many support tickets are pending?", sql, [], [], facts=window) is None


def test_boundary_words_must_match_the_comparison():
    cases = [
        (
            "SELECT COUNT(*) AS n FROM orders WHERE amount_cents >= 5",
            "How many orders are above 5?",
        ),
        ("SELECT COUNT(*) AS n FROM orders WHERE amount_cents >= 5", "How many are over five?"),
        ("SELECT COUNT(*) AS n FROM orders WHERE amount_cents > 5", "How many are at least 5?"),
        ("SELECT COUNT(*) AS n FROM orders WHERE amount_cents <= 5", "How many are below 5?"),
        ("SELECT COUNT(*) AS n FROM orders WHERE amount_cents <= 5", "How many are less than 5?"),
        ("SELECT COUNT(*) AS n FROM orders WHERE amount_cents < 5", "How many are at most 5?"),
    ]
    for sql, text in cases:
        assert hard_reject(text, sql, [], []) == "boundary_word", text
    # the right phrase passes
    assert hard_reject("How many are more than 5?", cases[2][0], [], []) is None
    assert hard_reject("How many are at least 5 units?", cases[0][0], [], []) is None
    assert hard_reject("How many are under 5 units?", cases[5][0], [], []) is None


def test_boundary_rule_needs_a_literal_on_the_comparison():
    sql = "SELECT COUNT(*) AS n FROM orders WHERE amount_cents > cost_cents"
    assert qfilter.boundary_reject("How many orders are over the cost?", sql) is None


# --- golden guard ------------------------------------------------------------------------


def test_golden_guard_flags_near_copies_only():
    gold = ["How many active users did we have in the last 7 days, with a successful login?"]
    guard = GoldenGuard(gold)
    assert guard.hits(gold[0])
    assert guard.hits(gold[0].replace("active users", "active user"))
    assert not guard.hits("How many refunds were issued to customers in Germany last year?")


def test_select_drops_golden_overlap_and_counts_it():
    gold = [Q_CENTRAL_1]
    rows = [_row(SQL_A, [("colloquial", gold[0]), ("formal", Q_OUTLIER)])]
    kept, stats = _select(rows, golden_questions=gold)
    assert _questions(kept) == [Q_OUTLIER]
    assert stats["reasons"]["golden_overlap"] == 1


def test_load_golden_questions_reads_repo_files():
    questions = load_golden_questions()
    assert len(questions) > 100
    assert all(isinstance(q, str) and q for q in questions)


# --- consistency pick and style diversity -----------------------------------------------


def test_consistency_pick_keeps_the_two_central_questions():
    rows = [
        _row(
            SQL_A,
            [("colloquial", Q_CENTRAL_1), ("formal", Q_CENTRAL_2), ("concise", Q_OUTLIER)],
        )
    ]
    kept, stats = _select(rows)
    assert sorted(_questions(kept)) == sorted([Q_CENTRAL_1, Q_CENTRAL_2])
    assert stats["reasons"]["per_sql_cap"] == 1


def test_style_diversity_never_keeps_two_of_the_same_style():
    rows = [
        _row(
            SQL_A,
            [
                ("colloquial", Q_CENTRAL_1),
                ("colloquial", Q_CENTRAL_2),
                ("colloquial", Q_OUTLIER),
            ],
        )
    ]
    kept, stats = _select(rows)
    assert len(kept[0]["candidates"]) == 1
    assert stats["reasons"]["style_repeat"] == 2


def test_near_duplicate_across_styles_is_dropped():
    dup = Q_CENTRAL_1
    rows = [_row(SQL_A, [("colloquial", dup), ("formal", dup + " ")])]
    kept, stats = _select(rows, per_sql=2)
    assert len(_questions(kept)) == 1
    assert stats["reasons"]["near_duplicate"] == 1


def test_per_sql_limit_is_configurable():
    rows = [
        _row(
            SQL_A,
            [("colloquial", Q_CENTRAL_1), ("formal", Q_CENTRAL_2), ("concise", Q_OUTLIER)],
        )
    ]
    kept, _ = _select(rows, per_sql=1)
    assert len(_questions(kept)) == 1


def test_groups_are_per_sql_not_global():
    rows = [
        _row(SQL_A, [("colloquial", Q_CENTRAL_1)]),
        _row(SQL_B, [("colloquial", Q_CENTRAL_1)]),
    ]
    kept, stats = _select(rows)
    assert stats["rows_out"] == 2
    assert stats["reasons"].get("near_duplicate", 0) == 0


# --- skeleton cap, stats, determinism ----------------------------------------------------


def test_skeleton_cap_limits_questions_per_shape():
    sql_a2 = SQL_A.replace("500", "700")  # same skeleton, different literal
    rows = [
        _row(SQL_A, [("colloquial", Q_CENTRAL_1)]),
        _row(sql_a2, [("formal", Q_CENTRAL_2)]),
    ]
    kept, stats = _select(rows, skeleton_cap=1)
    assert len(_questions(kept)) == 1
    assert stats["reasons"]["skeleton_cap"] == 1


def test_stats_account_for_every_candidate():
    rows = [
        _row(SQL_A, [("colloquial", "short"), ("formal", Q_CENTRAL_1), ("concise", "")]),
        {"sql": "", "tables": [], "candidates": [{"style": "x", "question": Q_OUTLIER}]},
    ]
    kept, stats = _select(rows)
    assert stats["rows_in"] == 2
    assert stats["candidates_in"] == 4
    assert stats["candidates_out"] == len(_questions(kept)) == 1
    assert stats["reasons"]["too_short"] == 1
    assert stats["reasons"]["empty"] == 1
    assert stats["reasons"]["bad_row"] == 1


def test_output_is_deterministic_and_keeps_row_fields():
    rows = [
        _row(SQL_A, [("colloquial", Q_CENTRAL_1), ("formal", Q_CENTRAL_2), ("concise", Q_OUTLIER)]),
        _row(SQL_B, [("imperative", Q_OUTLIER), ("interrogative", Q_CENTRAL_2)], ["invoice_lines"]),
    ]
    first = _select(rows)
    second = _select(rows)
    assert first == second
    assert first[0][0]["pattern"] == "count"
    assert first[0][1]["tables"] == ["invoice_lines"]


def test_cli_roundtrip(tmp_path: Path):
    src = tmp_path / "in.jsonl"
    dst = tmp_path / "out" / "kept.jsonl"
    rows = [_row(SQL_A, [("colloquial", Q_CENTRAL_1), ("formal", "too short")])]
    src.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert qfilter.main(["--in", str(src), "--out", str(dst)]) == 0
    out = [json.loads(line) for line in dst.read_text(encoding="utf-8").splitlines()]
    assert len(out) == 1
    assert out[0]["candidates"] == [{"style": "colloquial", "question": Q_CENTRAL_1}]


def test_report_lists_top_reasons_with_samples(capsys):
    rows = [
        _row(SQL_A, [("colloquial", "short one"), ("formal", "tiny"), ("concise", Q_CENTRAL_1)]),
    ]
    rejected: list[tuple[str, str]] = []
    _, stats = _select(rows, rejected=rejected)
    text = qfilter.format_report(stats, rejected)
    assert "too_short: 2" in text
    assert "[too_short] sample questions:" in text
    assert "  - short one" in text


def test_cli_report_flag_prints_samples(tmp_path: Path, capsys):
    src = tmp_path / "in.jsonl"
    dst = tmp_path / "kept.jsonl"
    rows = [_row(SQL_A, [("colloquial", Q_CENTRAL_1), ("formal", "too short")])]
    src.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert qfilter.main(["--in", str(src), "--out", str(dst), "--report"]) == 0
    out = capsys.readouterr().out
    assert "sample questions" in out
    assert "too short" in out


def test_report_shows_counts_and_samples_for_every_reason():
    rows = [
        _row(
            SQL_A,
            [
                ("colloquial", "tiny"),
                ("formal", "How many billing events were there over five dollars?"),
                ("concise", "How many succeeded billing events were there over five?"),
            ],
        )
    ]
    rejected: list[tuple[str, str]] = []
    _, stats = _select(rows, rejected=rejected)
    text = qfilter.format_report(stats, rejected)
    assert "missing_fact: 1" in text
    assert "[missing_fact] sample questions:" in text
    assert "  - How many billing events were there over five dollars?" in text
    assert "[too_short] sample questions:" in text


# --- fact gate and consistency tie-break in select_questions ----------------------------


def test_select_rejects_missing_fact_and_boundary_word():
    rows = [
        _row(
            SQL_A,
            [
                ("colloquial", "How many billing events were there over five dollars?"),
                ("formal", "How many succeeded billing events were above five dollars?"),
                ("concise", Q_OUTLIER),
            ],
        )
    ]
    rejected: list[tuple[str, str]] = []
    kept, stats = _select(rows, rejected=rejected)
    assert stats["reasons"]["missing_fact"] == 1
    assert stats["reasons"].get("boundary_word", 0) == 0  # '>' with 'above' is fine
    assert _questions(kept)
    assert all("succeeded" in q for q in _questions(kept))


def test_boundary_word_is_counted_in_select():
    sql = "SELECT COUNT(*) AS n FROM orders WHERE status = 'succeeded' AND amount_cents >= 5"
    rows = [_row(sql, [("formal", "How many succeeded orders are above five cents?")])]
    kept, stats = _select(rows)
    assert kept == []
    assert stats["reasons"]["boundary_word"] == 1


def test_consistency_tie_prefers_candidate_with_more_facts():
    base = "How many succeeded billing events were there over five dollars?"
    extra = "How many succeeded billing events were there over five dollars last month?"
    rows = [
        {
            **_row(SQL_A, [("colloquial", base), ("formal", extra)]),
            "facts": [{"kind": "window", "value": "last month"}],
        }
    ]
    kept, _ = _select(rows, per_sql=1)
    assert _questions(kept) == [extra]


def test_row_facts_are_gated_in_select():
    rows = [
        {
            **_row(SQL_A, [("colloquial", Q_CENTRAL_1), ("formal", Q_CENTRAL_2)]),
            "facts": [{"kind": "literal", "value": "refunded"}],
        }
    ]
    kept, stats = _select(rows)
    assert kept == []
    assert stats["reasons"]["missing_fact"] == 2
