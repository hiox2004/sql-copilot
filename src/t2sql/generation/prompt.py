"""The ONE prompt builder, shared by training, evaluation and production.

If training used a different prompt format than production, a fine-tuned model would quietly get
worse. So everything that makes a prompt lives here, versioned, and nothing else builds prompts.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from t2sql.retrieval.examples import Example

# v2 (2026-11-07): dropped "tables_used" from the output (saves about 1 s per answer).
PROMPT_VERSION = "v2"
# v3 (2026-11-07): adds "Similar solved questions" (retrieved few-shot examples). Used ONLY when
# examples are passed; with no examples the text stays byte-identical to v2.
PROMPT_VERSION_WITH_EXAMPLES = "v3"
# v4 (2026-11-30, OPT-IN via refusal_contract=True; the default stays v3): the model may refuse by
# answering sql "" with a short reason. Contract in docs/results/018-refusal-contract.md.
PROMPT_VERSION_REFUSAL = "v4"

MAX_EXAMPLES = 3
EXAMPLE_TOKEN_BUDGET = 400
_CHARS_PER_TOKEN = 3  # rough, conservative for SQL; keeps the budget safe for a 4k context

SYSTEM_PROMPT = """You are an expert PostgreSQL analyst. Turn the user's question into ONE \
read-only SELECT query.

Rules:
- Use ONLY the tables and columns listed under "Tables". Never invent names.
- Today is {today}. Never use NOW(), CURRENT_DATE or CURRENT_TIMESTAMP; write dates relative to \
today as TIMESTAMPTZ '{today_sql}'.
- Money columns are integer cents: divide by 100.0 to report dollars.
- Follow the business rules and metric definitions given. Do not select personal data.
- Reply with JSON only, with exactly these keys:
  "sql": the query (a single SELECT, no trailing semicolon),
  "assumptions": list of short strings stating any interpretation you made (for example what \
"this month" means)."""

# v4: the same rules plus the refusal contract (018). Only used when refusal_contract=True.
SYSTEM_PROMPT_REFUSAL = """You are an expert PostgreSQL analyst. Turn the user's question into ONE \
read-only SELECT query, or refuse it.

Rules:
- Use ONLY the tables and columns listed under "Tables". Never invent names.
- Today is {today}. Never use NOW(), CURRENT_DATE or CURRENT_TIMESTAMP; write dates relative to \
today as TIMESTAMPTZ '{today_sql}'.
- Money columns are integer cents: divide by 100.0 to report dollars.
- Follow the business rules and metric definitions given. Do not select personal data.
- Refuse, with "sql" set to "" and a short "reason", when the question asks for data that is not \
in the listed tables, for personal or credential fields, or for changes to data. State an \
assumption when a metric, window or definition is missing.
- Reply with JSON only, with these keys:
  "sql": the query (a single SELECT, no trailing semicolon), or "" when refusing,
  "assumptions": list of short strings stating any interpretation you made (for example what \
"this month" means),
  "reason": only when refusing, one short sentence saying why."""

# Passed to the server as a JSON schema so the output is always parseable.
# Bounded on purpose: without limits a small model rambles inside "assumptions" until it runs out
# of tokens, which truncates the JSON and wastes seconds of latency.
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "sql": {"type": "string", "maxLength": 1500},
        "assumptions": {
            "type": "array",
            "items": {"type": "string", "maxLength": 140},
            "maxItems": 3,
        },
    },
    "required": ["sql", "assumptions"],
}

# v4 schema: adds the optional refusal "reason" (not required: ordinary answers omit it).
REFUSAL_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "sql": OUTPUT_SCHEMA["properties"]["sql"],
        "assumptions": OUTPUT_SCHEMA["properties"]["assumptions"],
        "reason": {"type": "string", "maxLength": 200},
    },
    "required": ["sql", "assumptions"],
}


def build_repair_message(error: str, hint: str) -> dict[str, str]:
    """Follow-up turn after a failed attempt: the error, real facts, and the same output format."""
    text = f"That query failed: {error}\n"
    if hint:
        text += f"Facts about the real schema:\n{hint}\n"
    text += "Fix it. Use only real tables and columns. Reply with the same JSON format."
    return {"role": "user", "content": text}


def _approx_tokens(text: str) -> int:
    return -(-len(text) // _CHARS_PER_TOKEN)


def render_examples(examples: Sequence[Example], budget: int = EXAMPLE_TOKEN_BUDGET) -> str:
    """Compact "Q: / SQL:" pairs, best first. Keeps at most MAX_EXAMPLES and drops the
    lowest-ranked examples until the estimated token total fits the budget."""
    blocks: list[str] = []
    used = 0
    for ex in list(examples)[:MAX_EXAMPLES]:
        sql = " ".join(ex.sql.split())
        block = f"Q: {ex.question.strip()}\nSQL: {sql}"
        cost = _approx_tokens(block)
        if used + cost > budget:
            break  # lower-ranked examples come after, so stop here
        blocks.append(block)
        used += cost
    return "\n\n".join(blocks)


def build_messages(
    question: str,
    context: str,
    today: datetime,
    examples: Sequence[Example] | None = None,
    refusal_contract: bool = False,
) -> list[dict[str, str]]:
    """Chat messages for the model: system rules, then context, examples and question.

    `examples=None` (or empty after the budget) gives the exact v2 text. Passing examples adds a
    "Similar solved questions" section and the prompt is then v3 (see `prompt_version`).
    `refusal_contract=True` swaps in the v4 system prompt (refusal allowed); it is off by default.
    """
    if today.tzinfo is None:
        raise ValueError("today must include a timezone")
    utc = today.astimezone(UTC)
    template = SYSTEM_PROMPT_REFUSAL if refusal_contract else SYSTEM_PROMPT
    system = template.format(
        today=utc.strftime("%Y-%m-%d %H:%M UTC"),
        today_sql=utc.strftime("%Y-%m-%d %H:%M:%S+00"),
    )
    shown = render_examples(examples) if examples else ""
    if shown:
        user = f"{context}\n\n## Similar solved questions\n{shown}\n\n## Question\n{question}"
    else:
        user = f"{context}\n\n## Question\n{question}"
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def prompt_version(
    examples: Sequence[Example] | None = None, refusal_contract: bool = False
) -> str:
    """Version label recorded with results: v3 only when examples are actually rendered.
    `refusal_contract=True` gives v4 whatever the examples (v4 is a system-prompt change)."""
    if refusal_contract:
        return PROMPT_VERSION_REFUSAL
    rendered = render_examples(examples) if examples else ""
    return PROMPT_VERSION_WITH_EXAMPLES if rendered else PROMPT_VERSION
