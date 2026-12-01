import json
from datetime import UTC, datetime
from types import SimpleNamespace

from training.data_gen import verbalize as v

REF = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)  # the saas profile date

SQL_A = "SELECT COUNT(*) AS total_orders FROM orders WHERE created_at >= NOW() - INTERVAL '30 days'"
SQL_B = "SELECT plan_tier, SUM(mrr_cents) / 100.0 AS mrr FROM subscriptions GROUP BY plan_tier"
TABLES_A = ["orders"]


def good_reply(styles, texts=None):
    texts = texts or [f"How many orders came in over the last 30 days, number {i}?" for i in styles]
    items = []
    for i, style in enumerate(styles):
        item = {"style": style, "question": texts[i] if isinstance(texts, list) else texts}
        items.append(item)
    return json.dumps(items)


def fake_chat(replies):
    """Returns the scripted replies in order and records every call."""
    calls = []
    queue = list(replies)

    def chat(messages):
        calls.append(messages)
        return queue.pop(0) if queue else "[]"

    chat.calls = calls
    return chat


def test_parse_candidates_accepts_well_formed_list():
    styles = ["formal", "concise"]
    text = "Here you go:\n" + json.dumps(
        [{"style": "formal", "question": "How many orders  came in?"}, {"question": "Orders?"}]
    )
    out = v.parse_candidates(text, styles)
    assert out == [
        {"style": "formal", "question": "How many orders came in?"},
        {"style": "concise", "question": "Orders?"},
    ]


def test_parse_candidates_rejects_wrong_shape():
    styles = ["formal", "concise"]
    assert v.parse_candidates("no json here", styles) is None
    assert v.parse_candidates('[{"question": "one"}]', styles) is None  # wrong length
    assert v.parse_candidates('[{"question": ""}, {"question": "x"}]', styles) is None
    assert v.parse_candidates('{"question": "x"}', styles) is None  # not a list


def test_leak_checks():
    assert v.leak_problems("How many orders in the last 30 days?", SQL_A, TABLES_A) == []
    assert any(
        "snake_case" in p
        for p in v.leak_problems("Total per plan_tier, please", SQL_B, ["subscriptions"])
    )
    assert any("SQL" in p for p in v.leak_problems("Write the SQL for orders", SQL_A, TABLES_A))
    assert any(
        "number" in p for p in v.leak_problems("Orders in the last 7 days?", SQL_A, TABLES_A)
    )
    assert (
        v.leak_problems("Revenue from the last 30 days, from paying customers", SQL_A, TABLES_A)
        == []
    )


def test_styles_are_four_distinct_and_stable():
    a = v.styles_for(SQL_A, seed=1)
    assert len(a) == 4 and len(set(a)) == 4
    assert set(a) <= set(v.STYLES)
    assert v.styles_for(SQL_A, seed=1) == a


def test_generate_retries_then_succeeds():
    record = {"sql": SQL_A, "tables": TABLES_A}
    styles = v.styles_for(SQL_A)
    bad_leak = good_reply(styles, texts=["Count the total_orders, please"] * 4)
    chat = fake_chat(["not json", bad_leak, good_reply(styles)])
    cands, error = v.generate_for_record(record, chat, "CTX", "DEFS", ref_now=REF)
    assert error == "" and len(cands) == 4
    assert [c["style"] for c in cands] == styles
    assert len(chat.calls) == 3  # two retries used


def test_generate_gives_up_after_max_retries():
    record = {"sql": SQL_A, "tables": TABLES_A}
    chat = fake_chat(["junk"] * 10)
    cands, error = v.generate_for_record(record, chat, "CTX", "DEFS", ref_now=REF)
    assert cands is None and "unparseable" in error
    assert len(chat.calls) == v.MAX_RETRIES + 1


def test_prompt_contains_context_definitions_sql_and_rules():
    msgs = v.build_messages("CTXTEXT", "DEFTEXT", SQL_A, ["formal"] * 4, ["Filter: x is 1."])
    text = msgs[1]["content"]
    assert "CTXTEXT" in text and "DEFTEXT" in text and SQL_A in text
    assert "snake_case" in text
    assert "1. Filter: x is 1." in text
    assert "at least" in text and "'at most'" in text
    assert "vague-but-answerable" not in text


def test_run_resume_and_sha1_done_set(tmp_path):
    out = tmp_path / "verbalized.jsonl"
    records = [
        {"sql": SQL_A, "tables": TABLES_A, "pattern": "p1"},
        {"sql": SQL_B, "tables": ["subscriptions"]},
    ]
    ctx = lambda r: ("CTX", "DEFS")  # noqa: E731
    styles_a = v.styles_for(SQL_A)
    chat = fake_chat([good_reply(styles_a)])
    logs = []
    stats = v.run(records[:1], out, chat, ctx, "m", log=logs.append, ref_now=REF)
    assert stats["written"] == 1
    rows = v.load_jsonl(out)
    assert rows[0]["sql"] == SQL_A and rows[0]["gen_model"] == "m"
    assert len(rows[0]["candidates"]) == 4

    # A second run over both records only calls the model for the new one.
    styles_b = v.styles_for(SQL_B)
    chat2 = fake_chat(
        [good_reply(styles_b, texts=["Total subscription amount per plan tier, please?"] * 4)]
    )
    stats2 = v.run(records, out, chat2, ctx, "m", log=logs.append, ref_now=REF)
    assert stats2["written"] == 1 and stats2["skipped_done"] == 1
    assert len(chat2.calls) == 1
    assert [r["sql"] for r in v.load_jsonl(out)] == [SQL_A, SQL_B]


def test_failed_records_are_not_marked_done(tmp_path):
    out = tmp_path / "verbalized.jsonl"
    records = [{"sql": SQL_A, "tables": TABLES_A}]
    stats = v.run(
        records,
        out,
        fake_chat(["junk"] * 3),
        lambda r: ("C", "D"),
        "m",
        log=lambda _: None,
        ref_now=REF,
    )
    assert stats["failed"] == 1
    assert v.load_jsonl(out) == []
    assert v.done_keys(out) == set()
    failed = v.load_jsonl(tmp_path / "verbalized.failed.jsonl")
    assert failed and failed[0]["sql"] == SQL_A


def test_limit_and_progress_line(tmp_path):
    out = tmp_path / "v.jsonl"
    records = [{"sql": f"SELECT {i} AS x FROM orders", "tables": TABLES_A} for i in range(3)]
    logs = []
    replies = [good_reply(v.styles_for(r["sql"]), texts=["How many rows?"] * 4) for r in records]
    chat = fake_chat(replies)
    stats = v.run(
        records, out, chat, lambda r: ("C", "D"), "m", limit=2, log=logs.append, ref_now=REF
    )
    assert stats["written"] == 2
    assert len(v.load_jsonl(out)) == 2


def test_business_definitions_skip_pii_and_unrelated_metrics():
    dictionary = SimpleNamespace(
        tables={
            "orders": SimpleNamespace(
                description="Customer orders.",
                columns={
                    "status": SimpleNamespace(
                        pii=False, description="Order state.", values={"paid": "payment done"}
                    ),
                    "email": SimpleNamespace(pii=True, description="secret", values={}),
                },
            )
        },
        metrics={
            "revenue": SimpleNamespace(description="Revenue metric.", sql="SELECT 1 FROM orders"),
            "mrr": SimpleNamespace(description="MRR.", sql="SELECT 1 FROM subscriptions"),
        },
        global_rules=[SimpleNamespace(text="Money is in cents.")],
    )
    text = v.business_definitions(dictionary, ["orders"], SQL_A)
    assert "Customer orders." in text and "payment done" in text
    assert "Revenue metric." in text and "MRR." not in text
    assert "secret" not in text and "email" not in text
    assert "Money is in cents." in text


SQL_ANTI = (
    "SELECT COUNT(*) AS n FROM organizations p WHERE NOT EXISTS (SELECT 1 FROM subscriptions c "
    "WHERE c.org_id = p.id AND c.status = 'trialing')"
)
SQL_BUCKET = (
    "SELECT CASE WHEN score > (SELECT AVG(score) FROM csat_surveys) THEN 'above_average' "
    "ELSE 'at_or_below_average' END AS bucket, COUNT(*) AS n FROM csat_surveys "
    "WHERE score IS NOT NULL GROUP BY 1 ORDER BY n DESC, bucket ASC LIMIT 5"
)


def test_facts_cover_filters_nulls_order_limit_and_units():
    facts = " | ".join(v.sql_facts(SQL_BUCKET, ref_now=REF))
    assert "score has a value (NOT NULL)" in facts
    assert "Bucket 'above_average' when score is more than" in facts
    assert "Otherwise bucket 'at_or_below_average'" in facts
    assert "sort by n descending; then by (tie-break) bucket ascending" in facts
    assert "Return at most 5 rows" in facts
    assert "Group results by" in facts
    money = " | ".join(
        v.sql_facts("SELECT AVG(price_cents / 100.0) AS avg_usd FROM products", ref_now=REF)
    )
    assert "divided by 100" in money and "output column 'avg_usd'" in money


def test_facts_anti_join_and_date_window():
    facts = v.sql_facts(SQL_ANTI, ref_now=REF)
    assert any("no matching row exists in subscriptions" in f for f in facts)
    assert any("status is 'trialing'" in f for f in facts)
    assert any("matches the related outer row's id" in f for f in facts)
    window = " ".join(v.sql_facts(SQL_A, ref_now=REF))
    assert "2026-11-05 12:00 UTC" in window and "30 day" in window


def test_required_literals_skip_intervals_and_dates():
    assert v.required_literals(SQL_A) == []
    assert v.required_literals(SQL_ANTI) == ["trialing"]
    sql = "SELECT 1 FROM t WHERE status = 'past_due' AND x > 30 AND ts >= TIMESTAMPTZ '2026-11-05'"
    assert v.required_literals(sql) == ["past_due", "30"]


def test_literal_check_is_case_insensitive_and_accepts_number_words():
    assert v.missing_literals("Subs that are PAST DUE", ["past_due"]) == []
    assert v.missing_literals("Thirty days", ["30"]) == ["30"]
    assert v.missing_literals("Five of them", ["5"]) == []
    assert v.missing_literals("Fifteen of them", ["5"]) == ["5"]


def test_candidate_without_literal_is_dropped_and_counted():
    sql = "SELECT COUNT(*) AS n FROM orders WHERE status = 'paid'"
    styles = v.styles_for(sql)
    texts = ["How many paid orders?", "How many orders?", "Orders?", "Count the orders."]
    drops = v.Counter()
    record = {"sql": sql, "tables": ["orders"]}
    chat = fake_chat([good_reply(styles, texts=texts)])
    cands, error = v.generate_for_record(record, chat, "C", "D", drops=drops, ref_now=REF)
    assert error == "" and [c["question"] for c in cands] == ["How many paid orders?"]
    assert drops["missing_literal"] == 3


def test_run_writes_facts_version_and_skips_degenerate(tmp_path):
    out = tmp_path / "v.jsonl"
    records = [
        {"sql": SQL_A, "tables": TABLES_A, "degenerate": True},
        {"sql": SQL_ANTI, "tables": ["organizations", "subscriptions"]},
    ]
    chat = fake_chat(
        [
            good_reply(
                v.styles_for(SQL_ANTI),
                texts=["How many organizations have no trialing subscription?"] * 4,
            )
        ]
    )
    stats = v.run(records, out, chat, lambda r: ("C", "D"), "m", log=lambda _: None, ref_now=REF)
    assert stats["skipped_degenerate"] == 1 and stats["written"] == 1
    row = v.load_jsonl(out)[0]
    assert row["prompt_version"] == v.PROMPT_VERSION and row["facts"] and len(chat.calls) == 1


def test_unparseable_sql_is_a_failed_record_not_a_crash(tmp_path):
    out = tmp_path / "v.jsonl"
    stats = v.run(
        [{"sql": "SELEC broken ((", "tables": []}],
        out,
        fake_chat([]),
        lambda r: ("C", "D"),
        "m",
        log=lambda _: None,
        ref_now=REF,
    )
    assert stats["failed"] == 1 and v.load_jsonl(out) == []


def test_styles_no_longer_include_vague():
    assert "vague-but-answerable" not in v.STYLES


def test_order_by_ordinal_resolves_to_output_column():
    facts = " ".join(
        v.sql_facts("SELECT region, COUNT(*) AS n FROM t GROUP BY 1 ORDER BY 1 DESC", ref_now=REF)
    )
    assert "sort by region descending" in facts


def test_run_rows_carry_pool_template_fields(tmp_path):
    out = tmp_path / "v.jsonl"
    record = {
        "sql": SQL_A,
        "tables": TABLES_A,
        "pattern": "p1",
        "template": "t|orders",
        "question": "Count orders?",
    }
    chat = fake_chat([good_reply(v.styles_for(SQL_A))])
    v.run([record], out, chat, lambda r: ("C", "D"), "m", log=lambda _: None, ref_now=REF)
    row = v.load_jsonl(out)[0]
    assert row["template"] == "t|orders" and row["pattern"] == "p1"
    assert row["template_question"] == "Count orders?" and row["tables"] == TABLES_A


def test_backfill_template_joins_on_sha1_and_is_idempotent(tmp_path):
    pool = tmp_path / "pool.jsonl"
    out = tmp_path / "v.jsonl"
    pool_rows = [
        {
            "sql": SQL_A,
            "tables": TABLES_A,
            "pattern": "p1",
            "template": "t|orders",
            "question": "Q",
        },
        {"sql": SQL_B, "tables": ["subscriptions"], "pattern": "p2"},  # no template in pool
    ]
    pool.write_text("".join(json.dumps(r) + "\n" for r in pool_rows), encoding="utf-8")
    old_rows = [
        {"sql": SQL_A, "tables": TABLES_A, "pattern": "p1", "candidates": []},
        {"sql": SQL_B, "tables": ["subscriptions"], "pattern": "p2", "candidates": []},
        {"sql": "SELECT 9 FROM x", "tables": [], "pattern": None, "candidates": []},
    ]
    out.write_text("".join(json.dumps(r) + "\n" for r in old_rows), encoding="utf-8")

    assert v.backfill_template(out, pool) == 1
    rows = v.load_jsonl(out)
    assert rows[0]["template"] == "t|orders" and rows[0]["template_question"] == "Q"
    assert "template" not in rows[1] or rows[1]["template"] is None
    assert len(rows) == 3 and rows[2]["sql"] == "SELECT 9 FROM x"
    assert not (tmp_path / "v.jsonl.tmp").exists()
    assert v.backfill_template(out, pool) == 0  # second run changes nothing


def test_backfill_cli_flag_runs_without_model(tmp_path, capsys):
    pool = tmp_path / "pool.jsonl"
    out = tmp_path / "v.jsonl"
    pool.write_text(json.dumps({"sql": SQL_A, "template": "t"}) + "\n", encoding="utf-8")
    out.write_text(json.dumps({"sql": SQL_A, "candidates": []}) + "\n", encoding="utf-8")
    code = v.main(["--input", str(pool), "--output", str(out), "--backfill-template"])
    assert code == 0 and v.load_jsonl(out)[0]["template"] == "t"
