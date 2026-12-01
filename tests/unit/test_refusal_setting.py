"""REFUSAL_CONTRACT is read only in core/config.py: default on, yes/no words, bad values fail."""

import pytest

from t2sql.core.config import Settings


@pytest.fixture
def base_env(monkeypatch):
    monkeypatch.delenv("REFUSAL_CONTRACT", raising=False)


def load() -> Settings:
    return Settings.from_env(env_file=None)


def test_default_is_on(base_env):
    assert load().refusal_contract is True


def test_blank_value_means_not_set(base_env, monkeypatch):
    monkeypatch.setenv("REFUSAL_CONTRACT", "   ")
    assert load().refusal_contract is True


@pytest.mark.parametrize("word", ["off", "OFF", "0", "false", "No"])
def test_off_words(base_env, monkeypatch, word):
    monkeypatch.setenv("REFUSAL_CONTRACT", word)
    assert load().refusal_contract is False


@pytest.mark.parametrize("word", ["on", "1", "true", "YES"])
def test_on_words(base_env, monkeypatch, word):
    monkeypatch.setenv("REFUSAL_CONTRACT", word)
    assert load().refusal_contract is True


def test_unknown_word_fails_at_start_up(base_env, monkeypatch):
    monkeypatch.setenv("REFUSAL_CONTRACT", "maybe")
    with pytest.raises(ValueError, match="REFUSAL_CONTRACT"):
        load()
