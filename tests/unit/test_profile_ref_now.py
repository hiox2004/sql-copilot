"""The reference "today" is a profile field (data/profiles/<id>.yaml: ref_now).

The saas prompt must stay byte-identical to the text captured before the field existed (the
digests below came from that capture), and Northwind's dates must follow its own data.
"""

import hashlib
import importlib.util
import json
import pathlib
from datetime import UTC, datetime

import pytest

from t2sql.core.config import REPO_ROOT, Settings
from t2sql.core.profile import load_profile
from t2sql.core.schema_models import ColumnInfo, SchemaInfo, TableInfo
from t2sql.generation.prompt import build_messages

PROFILES = REPO_ROOT / "data" / "profiles"
QUESTION = "How many orders were placed this month?"
CONTEXT = "## Tables\nCREATE TABLE orders (id int, amount_cents int);\n\n## Metrics\nmrr: x"

# sha256 of json.dumps(messages, sort_keys=True), captured on the code before ref_now moved into
# the profile (prompt v1-style and v4 refusal system prompt, saas pinned date 2026-11-05 12:00 UTC).
SAAS_DIGEST = {
    False: "0d4910eb5e8d5555dcac4f5e4bacb4fa8103ad01c03ea31e5b0288e93b05bd66",
    True: "82521b3e6c264ad35843f21d8e4ad111dae6866c188224a4ac2093f4bdbfe7a7",
}


def _digest(messages: list[dict[str, str]]) -> str:
    return hashlib.sha256(
        json.dumps(messages, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def test_profiles_declare_ref_now():
    saas = load_profile(PROFILES / "saas.yaml")
    sem = load_profile(PROFILES / "saas_sem.yaml")
    northwind = load_profile(PROFILES / "northwind.yaml")
    pinned = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
    assert saas.ref_now == pinned
    assert sem.ref_now == pinned
    assert northwind.ref_now == datetime(1998, 5, 7, 0, 0, tzinfo=UTC)


def test_profile_ref_now_requires_timezone(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "id: bad\ndialect: postgres\nschema_name: public\ndictionary: x.yaml\n"
        "ref_now: '2026-11-05T12:00:00'\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="ref_now"):
        load_profile(bad)


@pytest.mark.parametrize("refusal", [False, True])
def test_saas_prompt_is_byte_identical(refusal):
    ref = load_profile(PROFILES / "saas.yaml").ref_now
    messages = build_messages(QUESTION, CONTEXT, ref, refusal_contract=refusal)
    assert _digest(messages) == SAAS_DIGEST[refusal]
    assert "Today is 2026-11-05 12:00 UTC." in messages[0]["content"]
    assert "TIMESTAMPTZ '2026-11-05 12:00:00+00'" in messages[0]["content"]


def test_northwind_prompt_uses_its_own_date():
    ref = load_profile(PROFILES / "northwind.yaml").ref_now
    system = build_messages(QUESTION, CONTEXT, ref)[0]["content"]
    assert "Today is 1998-05-07 00:00 UTC." in system
    assert "TIMESTAMPTZ '1998-05-07 00:00:00+00'" in system
    assert "2026" not in system


def test_settings_take_ref_now_from_profile(monkeypatch):
    monkeypatch.delenv("REF_NOW", raising=False)
    monkeypatch.setenv("PROFILE_ID", "northwind")
    assert Settings.from_env(env_file=None).ref_now == datetime(1998, 5, 7, tzinfo=UTC)
    monkeypatch.setenv("PROFILE_ID", "saas")
    assert Settings.from_env(env_file=None).ref_now == datetime(2026, 11, 5, 12, tzinfo=UTC)


def test_ref_now_env_overrides_profile(monkeypatch):
    monkeypatch.setenv("PROFILE_ID", "northwind")
    monkeypatch.setenv("REF_NOW", "2000-01-01 00:00:00+00")
    assert Settings.from_env(env_file=None).ref_now == datetime(2000, 1, 1, tzinfo=UTC)


def test_ref_now_env_without_timezone_is_refused(monkeypatch):
    monkeypatch.setenv("REF_NOW", "2000-01-01 00:00:00")
    with pytest.raises(ValueError, match="timezone"):
        Settings.from_env(env_file=None)


def _templates_module():
    path = pathlib.Path(__file__).parents[2] / "training" / "data_gen" / "templates.py"
    spec = importlib.util.spec_from_file_location("data_gen_templates_ref", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tiny_schema() -> SchemaInfo:
    return SchemaInfo(
        (
            TableInfo(
                "sales",
                (
                    ColumnInfo("id", "integer", True, ()),
                    ColumnInfo("amount_cents", "bigint", True, ()),
                    ColumnInfo("created_at", "timestamp with time zone", True, ()),
                ),
                ("id",),
            ),
        )
    )


def test_templates_follow_the_reference_date():
    tpl = _templates_module()
    ref = load_profile(PROFILES / "northwind.yaml").ref_now
    cands = tpl.generate_all(_tiny_schema(), None, 1, ref_now=ref)
    sqls = [c.sql for c in cands]
    windowed = [s for s in sqls if "INTERVAL" in s]
    assert windowed, "expected at least one windowed template"
    assert all("1998-05-07 00:00:00+00" in s for s in windowed)
    assert not any("2026-11-05" in s for s in sqls)


def test_templates_default_is_the_saas_pin():
    tpl = _templates_module()
    cands = tpl.generate_all(_tiny_schema(), None, 1)
    assert any("2026-11-05 12:00:00+00" in c.sql for c in cands if "INTERVAL" in c.sql)


def test_templates_reject_naive_ref_now():
    tpl = _templates_module()
    with pytest.raises(ValueError, match="timezone"):
        tpl.generate_all(_tiny_schema(), None, 1, ref_now=datetime(2026, 11, 5, 12))
