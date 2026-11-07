"""Pure display helpers of the Streamlit page."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))
import view  # noqa: E402


def result(**kw):
    base = {"ok": True, "columns": ["n"], "rows": [[1]], "truncated": False, "assumptions": [],
            "tables_used": ["users"], "attempts": 1, "seconds": 2.34, "sql": "SELECT 1",
            "error": None, "fallback": False, "prerepaired": False}
    return {**base, **kw}


def test_scalar_detection():
    assert view.is_scalar(result())
    assert not view.is_scalar(result(rows=[[1], [2]]))
    assert not view.is_scalar(result(columns=["a", "b"], rows=[[1, 2]]))
    assert not view.is_scalar(result(ok=False))


def test_format_value():
    assert view.format_value(1234567) == "1,234,567"
    assert view.format_value(12.0) == "12"
    assert view.format_value(12.345) == "12.35"
    assert view.format_value(None) == "-"
    assert view.format_value(True) == "yes"  # bool is not shown as the number 1
    assert view.format_value("pro") == "pro"


def test_pretty_label_and_seconds():
    assert view.pretty_label("active_users") == "Active users"
    assert view.seconds_text(2.34) == "2.3 s"
    assert view.seconds_text(150) == "2.5 min"


def test_csv_neutralises_formulas():
    out = view.rows_to_csv(["name", "=bad"], [["=HYPERLINK(1)", 5], ["-2+3", "ok"]]).decode()
    lines = out.splitlines()
    assert lines[0] == "name,'=bad"
    assert lines[1] == "'=HYPERLINK(1),5"
    assert lines[2] == "'-2+3,ok"
    assert view.rows_to_csv(["x"], [[-5]]).decode().splitlines()[1] == "-5"  # numbers untouched


def test_detail_lines_flags():
    assert not any("repair" in x for x in view.detail_lines(result()))
    assert any("repair" in x for x in view.detail_lines(result(attempts=2)))
    assert any("rule" in x for x in view.detail_lines(result(prerepaired=True)))
    assert any("broad" in x for x in view.detail_lines(result(fallback=True)))
    assert any("first rows" in x for x in view.detail_lines(result(truncated=True)))


def test_health_pills():
    assert view.health_pills(None) == [("API", False), ("Database", False), ("Model", False)]
    ok = view.health_pills({"status": "ok", "db": True, "model": False})
    assert ok == [("API", True), ("Database", True), ("Model", False)]


def test_history_dedupes_and_caps():
    history = []
    for i in range(12):
        history = view.history_push(history, f"q{i}", result())
    assert len(history) == view.HISTORY_LIMIT and history[0]["question"] == "q11"
    history = view.history_push(history, "q5", result())
    assert history[0]["question"] == "q5"
    assert [h["question"] for h in history].count("q5") == 1
