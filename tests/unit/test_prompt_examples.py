"""Prompt builder: v2 must stay byte-identical without examples; examples give v3."""

from datetime import UTC, datetime

from t2sql.generation import prompt
from t2sql.generation.prompt import (
    PROMPT_VERSION,
    PROMPT_VERSION_WITH_EXAMPLES,
    build_messages,
    prompt_version,
    render_examples,
)
from t2sql.retrieval.examples import Example

TODAY = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)

# Stored from the v2 builder before examples were added (2026-11-07). Do not edit to match new code.
V2_SYSTEM = (
    "You are an expert PostgreSQL analyst. Turn the user's question into ONE read-only SELECT "
    "query.\n\n"
    "Rules:\n"
    '- Use ONLY the tables and columns listed under "Tables". Never invent names.\n'
    "- Today is 2026-11-05 12:00 UTC. Never use NOW(), CURRENT_DATE or CURRENT_TIMESTAMP; write "
    "dates relative to today as TIMESTAMPTZ '2026-11-05 12:00:00+00'.\n"
    "- Money columns are integer cents: divide by 100.0 to report dollars.\n"
    "- Follow the business rules and metric definitions given. Do not select personal data.\n"
    "- Reply with JSON only, with exactly these keys:\n"
    '  "sql": the query (a single SELECT, no trailing semicolon),\n'
    '  "assumptions": list of short strings stating any interpretation you made (for example '
    'what "this month" means).'
)
V2_USER = "## Tables\n- t(a)\n\n## Question\nHow many open tickets?"


def _ex(i: int, sql_len: int = 40) -> Example:
    return Example(question=f"question number {i}", sql="SELECT " + "x" * sql_len)


def test_v2_output_is_byte_identical_without_examples() -> None:
    expected = [{"role": "system", "content": V2_SYSTEM}, {"role": "user", "content": V2_USER}]
    ctx = "## Tables\n- t(a)"
    q = "How many open tickets?"
    assert build_messages(q, ctx, TODAY) == expected
    assert build_messages(q, ctx, TODAY, None) == expected
    assert build_messages(q, ctx, TODAY, []) == expected
    assert prompt_version() == PROMPT_VERSION == "v2"


def test_examples_add_section_before_question_and_bump_version() -> None:
    msgs = build_messages("How many open tickets?", "## Tables\n- t(a)", TODAY, [_ex(1)])
    user = msgs[1]["content"]
    assert user.startswith("## Tables\n- t(a)\n\n## Similar solved questions\nQ: question number 1")
    assert user.endswith("\n\n## Question\nHow many open tickets?")
    assert msgs[0]["content"] == V2_SYSTEM
    assert prompt_version([_ex(1)]) == PROMPT_VERSION_WITH_EXAMPLES == "v3"


def test_at_most_three_examples_best_first() -> None:
    shown = render_examples([_ex(i, 5) for i in range(1, 6)])
    assert shown.count("Q: ") == 3
    assert "question number 3" in shown and "question number 4" not in shown


def test_budget_drops_lowest_ranked_first() -> None:
    big = _ex(1, 300)
    small = _ex(2, 10)
    big_only = render_examples([big])
    budget = prompt._approx_tokens(big_only)  # exactly enough for the first example
    assert render_examples([big, small], budget=budget) == big_only
    assert "question number 2" in render_examples([big, small])  # default budget fits both
    assert render_examples([big, small], budget=40) == ""


def test_sql_rendered_on_one_line() -> None:
    ex = Example(question="q", sql="SELECT a,\n   b\nFROM t")
    assert "SQL: SELECT a, b FROM t" in render_examples([ex])


def test_empty_after_budget_keeps_v2() -> None:
    huge = Example(question="q", sql="SELECT " + "x" * 5000)
    msgs = build_messages("How many open tickets?", "## Tables\n- t(a)", TODAY, [huge])
    assert msgs[1]["content"] == V2_USER.replace("## Tables\n- t(a)", "## Tables\n- t(a)")
    assert prompt_version([huge]) == "v2"


def test_module_constants() -> None:
    assert prompt.MAX_EXAMPLES == 3
    assert prompt.EXAMPLE_TOKEN_BUDGET == 400


def test_prompt_version_is_per_item_and_follows_rendering() -> None:
    from t2sql.generation.prompt import PROMPT_VERSION, PROMPT_VERSION_WITH_EXAMPLES

    assert prompt.prompt_version(None) == PROMPT_VERSION
    assert prompt.prompt_version([]) == PROMPT_VERSION
    assert prompt.prompt_version([_ex(1)]) == PROMPT_VERSION_WITH_EXAMPLES
