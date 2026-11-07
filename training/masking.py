"""Tokenise a chat example so that only the final assistant answer is trained on.

Labels are -100 everywhere except the answer tokens (and the end-of-turn token after them).

Works with both target models (Qwen3-4B-Instruct-2507 and Qwen2.5-Coder-1.5B-Instruct), which
both use ChatML (<|im_start|> / <|im_end|>). The prompt is the generation-prompt render; the target
is the answer content plus the end-of-turn marker. The Qwen3 template adds a reasoning wrapper to
the final assistant turn of a full render, so we never take the target from a full render.

Pure python: the tokenizer is passed in. It needs `apply_chat_template(messages, tokenize=False,
add_generation_prompt=...)` returning text, and `encode(text, add_special_tokens=False)` returning
ids. Unit-tested with a fake tokenizer (tests/unit/test_qlora_masking.py).
"""

IGNORE = -100
# ChatML end-of-turn, used by both target models. Passed explicitly so a future model can differ.
CHATML_END = "<|im_end|>"


def encode_example(
    tokenizer, messages: list[dict], max_len: int | None, end_of_turn: str = CHATML_END
) -> dict:
    """input_ids/labels/attention_mask; everything before the final answer gets label -100.

    The target is the answer content plus the end-of-turn marker, nothing else. We do not take
    the answer from the full chat render: Qwen3 inserts a reasoning wrapper there that the model
    never generates, and the generation prompt (add_generation_prompt=True) is what inference
    uses, so it is the prompt side. This is the same for both target models.
    """
    if not messages or messages[-1]["role"] != "assistant":
        raise ValueError("example must end with an assistant message")
    if not messages[-1]["content"].strip():
        raise ValueError("final assistant message is empty")
    prompt_text = tokenizer.apply_chat_template(
        messages[:-1], tokenize=False, add_generation_prompt=True
    )
    answer_text = messages[-1]["content"] + end_of_turn
    prompt_ids = list(tokenizer.encode(prompt_text, add_special_tokens=False))
    answer_ids = list(tokenizer.encode(answer_text, add_special_tokens=False))
    full_ids = prompt_ids + answer_ids
    if max_len is not None and len(full_ids) > max_len:
        raise ValueError(f"example has {len(full_ids)} tokens > max_len {max_len}")
    labels = [IGNORE] * len(prompt_ids) + answer_ids
    return {"input_ids": full_ids, "labels": labels, "attention_mask": [1] * len(full_ids)}


def encode_within_limit(
    tokenizer, rows: list[list[dict]], max_len: int, end_of_turn: str = CHATML_END
) -> tuple[list[dict], list[tuple[int, int]], int]:
    """Encode every example; DROP (never truncate) those longer than max_len.

    Returns (kept encoded examples, dropped as (row index, token count), longest token count).
    Malformed rows still raise: bad data should stop the run, long rows should not.
    """
    kept, dropped, longest = [], [], 0
    for i, messages in enumerate(rows):
        ex = encode_example(tokenizer, messages, None, end_of_turn=end_of_turn)
        n = len(ex["input_ids"])
        longest = max(longest, n)
        if n > max_len:
            dropped.append((i, n))
        else:
            kept.append(ex)
    return kept, dropped, longest
