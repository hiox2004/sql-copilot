import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from training.masking import IGNORE, encode_example  # noqa: E402


class FakeTok:
    """Prefix-stable template (Qwen2.5-like): one token per word, <role> markers."""

    def apply_chat_template(self, messages, tokenize=False, add_generation_prompt=False):
        out = ""
        for m in messages:
            out += f"<{m['role']}> {m['content']} <end> "
        if add_generation_prompt:
            out += "<assistant> "
        return out

    def encode(self, text, add_special_tokens=False):
        return text.replace("<end>", " <end>").replace("<|im_end|>", " <|im_end|>").split()


class Qwen3LikeTok(FakeTok):
    """Qwen3-like: the final assistant turn gets an empty reasoning wrapper, so the full render
    does not start with the generation prompt."""

    def apply_chat_template(self, messages, tokenize=False, add_generation_prompt=False):
        if add_generation_prompt:
            return super().apply_chat_template(messages, add_generation_prompt=True)
        out = ""
        for m in messages:
            if m["role"] == "assistant" and m is messages[-1]:
                out += f"<assistant> <think> </think> {m['content']} <end> "
            else:
                out += f"<{m['role']}> {m['content']} <end> "
        return out


MSGS = [
    {"role": "system", "content": "be safe"},
    {"role": "user", "content": "count users"},
    {"role": "assistant", "content": "select 1"},
]


def _trained(ex):
    return [t for t, lab in zip(ex["input_ids"], ex["labels"], strict=True) if lab != IGNORE]


def test_only_assistant_tokens_are_trained():
    ex = encode_example(FakeTok(), MSGS, 100, end_of_turn="<end>")
    assert _trained(ex) == ["select", "1", "<end>"]
    for tok in ("<system>", "be", "safe", "<user>", "count", "users"):
        i = ex["input_ids"].index(tok)
        assert ex["labels"][i] == IGNORE


def test_qwen3_style_template_trains_answer_only_without_think_wrapper():
    ex = encode_example(Qwen3LikeTok(), MSGS, 100, end_of_turn="<end>")
    assert _trained(ex) == ["select", "1", "<end>"]
    # The reasoning wrapper is not trained on (the model never generates it).
    assert "<think>" not in _trained(ex)


def test_default_end_marker_is_chatml():
    ex = encode_example(FakeTok(), MSGS, 100, end_of_turn="<|im_end|>")
    assert _trained(ex) == ["select", "1", "<|im_end|>"]


def test_rejects_bad_examples():
    with pytest.raises(ValueError):
        encode_example(FakeTok(), MSGS[:2], 100)
    with pytest.raises(ValueError):
        encode_example(FakeTok(), MSGS, 3)
    with pytest.raises(ValueError):
        encode_example(FakeTok(), MSGS[:2] + [{"role": "assistant", "content": "  "}], 100)
