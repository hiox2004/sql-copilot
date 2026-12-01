"""REF_NOW overrides the profile's date, and warns when it differs from it (review L2)."""

import logging
from datetime import UTC, datetime

import pytest

from t2sql.core.config import Settings

LOGGER = "t2sql.core.config"


def _settings(monkeypatch, **env: str) -> Settings:
    for name in ("REF_NOW", "PROFILE_ID"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return Settings.from_env(env_file=None)


def test_profile_date_is_used_without_override(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        settings = _settings(monkeypatch)
    assert settings.ref_now == datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
    assert not [r for r in caplog.records if r.name == LOGGER]


def test_override_that_differs_from_the_profile_wins_and_warns(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        settings = _settings(monkeypatch, REF_NOW="2000-01-01 00:00:00+00")
    assert settings.ref_now == datetime(2000, 1, 1, tzinfo=UTC)
    warnings = [r for r in caplog.records if r.name == LOGGER and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    # the warning names both values, so a stale .env line is easy to spot
    assert "2000-01-01T00:00:00+00:00" in message
    assert "2026-11-05T12:00:00+00:00" in message
    assert "'saas'" in message


def test_override_that_differs_from_northwind_names_northwind(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        settings = _settings(monkeypatch, PROFILE_ID="northwind", REF_NOW="2026-11-05 12:00:00+00")
    assert settings.ref_now == datetime(2026, 11, 5, 12, tzinfo=UTC)
    warnings = [r for r in caplog.records if r.name == LOGGER and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "'northwind'" in warnings[0].getMessage()
    assert "1998-05-07T00:00:00+00:00" in warnings[0].getMessage()


def test_override_equal_to_the_profile_date_does_not_warn(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        settings = _settings(monkeypatch, REF_NOW="2026-11-05 12:00:00+00")
    assert settings.ref_now == datetime(2026, 11, 5, 12, tzinfo=UTC)
    assert not [r for r in caplog.records if r.name == LOGGER]


def test_blank_override_means_not_set(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        settings = _settings(monkeypatch, REF_NOW="   ")
    assert settings.ref_now == datetime(2026, 11, 5, 12, tzinfo=UTC)
    assert not [r for r in caplog.records if r.name == LOGGER]


def test_override_without_timezone_is_still_refused(monkeypatch):
    with pytest.raises(ValueError, match="REF_NOW must include a timezone"):
        _settings(monkeypatch, REF_NOW="2000-01-01 00:00:00")
