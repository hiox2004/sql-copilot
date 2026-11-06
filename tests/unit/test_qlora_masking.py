import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from training.masking import IGNORE, encode_example  # noqa: E402


class FakeTok:
    """One token per word; <gen> marks the generation prompt."""

    def apply_chat_template(self, messages, tokenize=True, add_generation_prompt=False):
        out = []
        for m in messages:
            out += [f"<{m['role']}>"] + m["content"].split() + ["<end>"]
        if add_generation_prompt:
            out += ["<assistant>"]
        return out


MSGS = [
    {"role": "system", "content": "be safe"},
    {"role": "user", "content": "count users"},
    {"role": "assistant", "content": "select 1"},
]


def test_only_assistant_tokens_are_trained():
    ex = encode_example(FakeTok(), MSGS, 100)
    trained = [t for t, lab in zip(ex["input_ids"], ex["labels"], strict=True) if lab != IGNORE]
    assert trained == ["select", "1", "<end>"]
    for tok in ("<system>", "be", "safe", "<user>", "count", "users"):
        i = ex["input_ids"].index(tok)
        assert ex["labels"][i] == IGNORE


def test_rejects_bad_examples():
    with pytest.raises(ValueError):
        encode_example(FakeTok(), MSGS[:2], 100)
    with pytest.raises(ValueError):
        encode_example(FakeTok(), MSGS, 3)
