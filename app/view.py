"""Pure display helpers for the Streamlit page (no Streamlit, no network: easy to unit-test).

The page in `streamlit_app.py` only decides layout; every rule about *what* to show lives here.
"""

import csv
import io
from typing import Any

HISTORY_LIMIT = 8
# A spreadsheet treats a cell starting with one of these as a formula (CSV injection).
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def is_scalar(result: dict) -> bool:
    """True for a successful answer that is one value (e.g. a count): shown as a big number."""
    return bool(result.get("ok")) and len(result.get("columns", [])) == 1 and len(
        result.get("rows", [])
    ) == 1


def pretty_label(column: str) -> str:
    """'active_users' -> 'Active users'."""
    text = column.replace("_", " ").strip()
    return text[:1].upper() + text[1:] if text else column


def format_value(value: Any) -> str:
    """Human-readable cell. No unit guessing: cents vs dollars is the SQL's business."""
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return f"{value:,.0f}" if value == int(value) else f"{value:,.2f}"
    return str(value)


def seconds_text(seconds: float) -> str:
    return f"{seconds:.1f} s" if seconds < 100 else f"{seconds / 60:.1f} min"


def _safe_cell(value: Any) -> Any:
    if isinstance(value, str) and value.startswith(_FORMULA_STARTS):
        return "'" + value
    return value


def rows_to_csv(columns: list[str], rows: list[list[Any]]) -> bytes:
    """CSV bytes for the download button, with formula-looking text neutralised."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([_safe_cell(c) for c in columns])
    for row in rows:
        writer.writerow([_safe_cell(v) for v in row])
    return buffer.getvalue().encode("utf-8")


TRUST_BADGES: dict[str, tuple[str, str]] = {
    "confident": ("Confident", "green"),
    "check": ("Check this", "orange"),
    "none": ("Could not answer", "gray"),
}
AGREEMENT_NOT_MEASURED = "Agreement was not measured, so this answer is not confident."
_NOT_A_FLAG = ("Only ", "Agreement was not measured")


def trust_sentence(state: str, reasons: list[str], agreement: float | None) -> str:
    """One short line under the badge. A flag reason wins over the agreement wording."""
    if state == "confident":
        return "All sampled answers agree and no checks were raised."
    if state == "none":
        return reasons[0] if reasons else "No query was produced."
    flags = [r for r in reasons if not r.startswith(_NOT_A_FLAG)]
    if flags:
        return flags[0]
    if agreement is not None and agreement < 1.0:
        return "The model gave different answers when asked again."
    return AGREEMENT_NOT_MEASURED


def trust_view(result: dict) -> dict:
    """Badge label, colour (a Streamlit colour name), sentence and reasons for one answer.

    A result without a `trust` block (older API, or a withheld answer) is read as 'check' when it
    ran and 'none' when it did not, so an unknown state never looks confident.
    """
    trust = result.get("trust") or {}
    state = trust.get("state") or ("check" if result.get("ok") else "none")
    if state not in TRUST_BADGES:
        state = "check"
    reasons = [str(r) for r in trust.get("reasons") or []]
    agreement = trust.get("agreement")
    label, colour = TRUST_BADGES[state]
    return {
        "state": state,
        "label": label,
        "colour": colour,
        "sentence": trust_sentence(state, reasons, agreement),
        "reasons": reasons,
    }


def clarification_text(result: dict) -> str | None:
    """The one clarifying question for the user, or None."""
    text = result.get("clarification")
    return str(text) if text else None


def detail_lines(result: dict) -> list[str]:
    """Plain facts about how the answer was made, for the Details tab."""
    lines = [
        f"Tables used: {', '.join(result.get('tables_used') or []) or 'none'}",
        f"Model attempts: {result.get('attempts', 0)}",
        f"Examples used: {result.get('examples_used', 0)}",
        f"Time: {seconds_text(float(result.get('seconds', 0.0)))}",
    ]
    if result.get("sample_seconds"):
        lines.append(f"Extra checks took: {seconds_text(float(result['sample_seconds']))}")
    if result.get("prerepaired"):
        lines.append("The SQL was fixed automatically by a rule (no extra model call).")
    elif result.get("attempts", 0) > 1:
        lines.append("The first query failed its checks, so the model was asked to repair it.")
    if result.get("fallback"):
        lines.append("No table matched the question closely, so a broad set of tables was shown.")
    if result.get("truncated"):
        lines.append("Only the first rows are shown; the full answer is longer.")
    return lines


def health_pills(health: dict | None) -> list[tuple[str, bool]]:
    """(label, ok) for the status row. `None` means the API itself is unreachable."""
    if health is None:
        return [("API", False), ("Database", False), ("Model", False)]
    return [
        ("API", health.get("status") == "ok"),
        ("Database", bool(health.get("db"))),
        ("Model", bool(health.get("model"))),
    ]


def history_push(history: list[dict], question: str, result: dict) -> list[dict]:
    """Newest first, same question replaces its older entry, capped at HISTORY_LIMIT."""
    kept = [h for h in history if h["question"] != question]
    return ([{"question": question, "result": result}] + kept)[:HISTORY_LIMIT]
