"""JSON Schema of the model's answer, for constrained-output mode (client.chat(constrained=True)).

The answer shape is the one the pipeline already parses (parse_model_json needs a string `sql`)
and the prompt asks for (OUTPUT_SCHEMA in prompt.py: `sql` and `assumptions`). We reuse that
schema and add `tables_used` as an OPTIONAL array: prompt v2 dropped it, so requiring it would
ask the model for a field the prompt does not request. Pydantic-style validation downstream
stays the real check; the server-side schema only shapes the decoding.
"""

from typing import Any

from t2sql.generation.prompt import OUTPUT_SCHEMA

ANSWER_NAME = "answer"

ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        **OUTPUT_SCHEMA["properties"],
        "tables_used": {"type": "array", "items": {"type": "string"}},
    },
    "required": list(OUTPUT_SCHEMA["required"]),
}


def answer_response_format() -> dict[str, Any]:
    """The OpenAI-compatible response_format that llama-server accepts for json_schema."""
    return {
        "type": "json_schema",
        "json_schema": {"name": ANSWER_NAME, "schema": ANSWER_SCHEMA, "strict": True},
    }
