"""Tokenise a chat example so that only the assistant answer is trained on (labels = -100 else).

Pure python: the tokenizer is passed in (needs `apply_chat_template(messages, tokenize=True,
add_generation_prompt=...)` returning a list of ids), so it is unit-tested with a fake.
"""

IGNORE = -100


def encode_example(tokenizer, messages: list[dict], max_len: int) -> dict:
    """input_ids/labels/attention_mask; system+user tokens get label -100."""
    if not messages or messages[-1]["role"] != "assistant":
        raise ValueError("example must end with an assistant message")
    prompt_ids = list(
        tokenizer.apply_chat_template(messages[:-1], tokenize=True, add_generation_prompt=True)
    )
    full_ids = list(tokenizer.apply_chat_template(messages, tokenize=True))
    if full_ids[: len(prompt_ids)] != prompt_ids:
        raise ValueError("chat template is not prefix-stable: cannot find the answer span")
    if len(full_ids) > max_len:
        raise ValueError(f"example has {len(full_ids)} tokens > max_len {max_len}")
    labels = [IGNORE] * len(prompt_ids) + full_ids[len(prompt_ids) :]
    return {"input_ids": full_ids, "labels": labels, "attention_mask": [1] * len(full_ids)}
