import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2]))
from training.data_gen import audit  # noqa: E402


def row(
    question,
    sql,
    context="## Tables\nTABLE orders\n## Business metrics\nnone",
    kind=None,
    assumptions=None,
    template="p|orders",
):
    user = f"{context}\n\n## Question\n{question}"
    answer = {"sql": sql, "assumptions": assumptions or []}
    meta = {"pattern": "p", "template": template, "kind": kind or "template", "tables": []}
    return {
        "messages": [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": user},
            {"role": "assistant", "content": json.dumps(answer)},
        ],
        "meta": meta,
    }


def test_near_golden_flags_copy_and_passes_new_question():
    golden = ["how many active users did we have in the last 7 days"]
    same = row("How many active users did we have in the last 7 days", "SELECT 1")
    other = row("List every plan name alphabetically", "SELECT 1")
    assert audit.check_near_golden([same], golden)
    assert audit.check_near_golden([other], golden) == []


def test_now_call_flagged_in_sql_only():
    assert audit.check_now([row("q", "SELECT NOW()")]) == ["q"]
    assert audit.check_now([row("q2", "SELECT 1")]) == []


def test_pii_name_in_tables_section_and_sql():
    names = {"email"}
    ctx = "## Tables\nTABLE users\n  email text\n## Business metrics\n"
    assert audit.check_pii([row("q", "SELECT 1", context=ctx)], names, None)
    assert audit.check_pii([row("q2", "SELECT email FROM users")], names, None)
    assert audit.check_pii([row("q3", "SELECT id FROM users")], names, None) == []


def test_ambiguous_pii_name_is_not_a_pii_name():
    pii = {("users", "email"), ("orders", "id")}
    all_columns = {"email", "id", "name"}
    assert audit.pii_names(pii, all_columns) == set()
    assert audit.pii_names({("users", "email")}, {"name"}) == {"email"}


def test_duplicates_detected():
    r = row("q", "SELECT 1")
    assert audit.check_duplicates([r, json.loads(json.dumps(r))])
    assert audit.check_duplicates([r, row("q2", "SELECT 1")]) == []


def test_json_check_requires_sql_unless_abstain():
    ok = row("q", "SELECT 1")
    abstain = {
        "messages": [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "## Tables\nx\n\n## Question\nq"},
            {"role": "assistant", "content": json.dumps({"assumptions": [], "refusal": "no"})},
        ],
        "meta": {"kind": "abstain", "pattern": "a", "template": "a|x", "tables": []},
    }
    missing_sql = json.loads(json.dumps(abstain))
    missing_sql["meta"]["kind"] = "template"
    broken = row("q2", "SELECT 1")
    broken["messages"][-1]["content"] = "not json"
    assert audit.check_json([ok, abstain]) == []
    assert audit.check_json([missing_sql])
    assert audit.check_json([broken])


def test_guard_flags_write_sql_and_skips_abstain():
    from t2sql.core.config import REPO_ROOT
    from t2sql.core.profile import load_profile
    from t2sql.dialects import get_dialect

    dialect = get_dialect(load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml").dialect)
    kwargs = {"dialect": dialect, "allowed_tables": {"orders"}, "blocked_columns": ()}
    assert audit.check_guard([row("q", "DELETE FROM orders")], kwargs)
    assert audit.check_guard([row("q", "SELECT id FROM orders")], kwargs) == []
    no_sql = row("q", "SELECT 1")
    no_sql["messages"][-1]["content"] = json.dumps({"assumptions": []})
    assert audit.check_guard([no_sql], kwargs) == []


def test_assumptions_length_and_pii():
    long_text = "x" * 141
    r1 = row("q", "SELECT 1", assumptions=[long_text])
    r2 = row("q2", "SELECT 1", assumptions=["Uses the email column for matching."])
    r3 = row("q3", "SELECT 1", assumptions=["Money is in cents."])
    names = {"email"}
    assert audit.check_assumptions([r1], names)
    assert audit.check_assumptions([r2], names)
    assert audit.check_assumptions([r3], names) == []


def test_repair_rows_must_point_at_pool_sql():
    pool = {audit.norm_sql("SELECT  id FROM orders;")}
    good = row("q", "select id from orders", kind="repair")
    bad = row("q2", "SELECT zzz FROM orders", kind="repair")
    plain = row("q3", "SELECT zzz FROM orders", kind="template")
    assert audit.check_repair_in_pool([good, bad, plain], pool) == [
        "repair target not in verified pool: 'q2'"
    ]


def test_val_paraphrase_absent_from_train():
    train = [row("How many users?", "SELECT 1")]
    held_leak = row("how many users?", "SELECT 2")
    held_ok = row("List plans", "SELECT 3")
    assert audit.check_val_paraphrase(train, [held_leak]) == ["how many users?"]
    assert audit.check_val_paraphrase(train, [held_ok]) == []


def test_val_leak_and_curve_nested():
    train = [row("a", "SELECT 1")]
    val_same = row("b", "SELECT 1")
    val_same["meta"]["template"] = train[0]["meta"]["template"]
    assert audit.check_val_leak(train, [val_same]) == ["p|orders"]
    val_ok = row("c", "SELECT 2", template="other")
    assert audit.check_val_leak(train, [val_ok]) == []
    assert audit.check_curve_nested(train, [train[0]]) == []
    assert audit.check_curve_nested(train, [val_ok]) == ["c"]


def test_kind_share_warnings_are_warnings_only():
    train = [row(f"q{i}", "SELECT 1", kind="template") for i in range(10)]
    warns = audit.kind_share_warnings(train)
    assert any(w.startswith("paraphrase") for w in warns)
    assert audit.kind_share_warnings([]) == []


def test_template_key_required():
    good = row("q", "SELECT 1")
    bad = row("q2", "SELECT 1", template="")
    assert audit.check_template_key([good]) == []
    assert audit.check_template_key([bad]) == ["q2"]


def test_token_budget_flags_oversized_prompt():
    small = row("q", "SELECT 1")
    big_context = "## Tables\n" + "x" * 20000 + "\n## Business metrics\n"
    big = row("q2", "SELECT 1", context=big_context)
    assert audit.check_token_budget([small]) == []
    assert audit.check_token_budget([big])
    assert audit.max_prompt_tokens([small, big]) > audit.CONTEXT_TOKENS


def test_val_paraphrase_must_be_nonempty_when_paraphrase_rows_exist():
    para = row("q", "SELECT 1", kind="paraphrase")
    template = row("q2", "SELECT 2")
    assert audit.check_val_paraphrase_nonempty([para, template], []) != []
    assert audit.check_val_paraphrase_nonempty([template], []) == []
    assert audit.check_val_paraphrase_nonempty([para], [para]) == []


def test_arms_comparable_fails_when_val_differs():
    v = row("val q", "SELECT 1")
    same = {"A1": {"val": [v], "val_paraphrase": []}, "A2": {"val": [v], "val_paraphrase": []}}
    assert audit.check_arms_comparable(same) == []
    other = dict(same)
    other["A3"] = {"val": [row("other", "SELECT 2")], "val_paraphrase": []}
    problems = audit.check_arms_comparable(other)
    assert problems and problems[0].startswith("A3 val differs")
    assert audit.check_arms_comparable({"A1": same["A1"]}) == []
