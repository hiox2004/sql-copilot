"""Test-split spend ledger: every run that touches the test split is written down once per config.

The golden test split is spent rarely (CLAUDE.md). Each spend is one line in eval/TEST_SPENDS.jsonl:
{date, label, config_hash, config, forced}. A spend is refused when the frozen eval does not match
eval/FROZEN.json, or when the same config was already spent (unless the caller forces it).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
HELD_OUT_TARGETS = ("test", "hard", "northwind")
LEDGER_PATH = REPO_ROOT / "eval" / "TEST_SPENDS.jsonl"
FREEZE_SCRIPT = REPO_ROOT / "scripts" / "freeze_eval.py"


class TestSpendError(RuntimeError):
    """The test split may not be spent: freeze check failed, or this config was already spent."""

    __test__ = False  # the name starts with "Test"; stop pytest from trying to collect it


def config_hash(config: dict) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _freeze_problems() -> list[str]:
    """The same check as `python scripts/freeze_eval.py --check` (empty list = OK)."""
    try:
        spec = importlib.util.spec_from_file_location("freeze_eval", FREEZE_SCRIPT)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {FREEZE_SCRIPT}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except ImportError:
        out = subprocess.run(
            [sys.executable, str(FREEZE_SCRIPT), "--check"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=REPO_ROOT,
        )
        if out.returncode == 0:
            return []
        lines = [ln.strip() for ln in (out.stdout + out.stderr).splitlines() if ln.strip()]
        return lines or ["freeze check failed"]
    return module.check()


def _target(config: dict) -> str | None:
    return config.get("target", config.get("split"))


def _read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def has_spend(config: dict, *, ledger_path: Path | None = None) -> bool:
    """True when this exact config was already recorded (used to resume a spend, not start one)."""
    digest = config_hash(config)
    return any(row.get("config_hash") == digest for row in _read_rows(ledger_path or LEDGER_PATH))


def check_and_record(
    config: dict,
    label: str,
    *,
    force: bool = False,
    ledger_path: Path | None = None,
) -> dict:
    """Refuse or record one test-split spend. Returns the appended row when allowed."""
    path = ledger_path or LEDGER_PATH
    problems = _freeze_problems()
    if problems:
        raise TestSpendError(
            "eval is not frozen-clean, test split not spent:\n  - " + "\n  - ".join(problems)
        )
    digest = config_hash(config)
    rows = _read_rows(path)
    earlier = [row for row in rows if row.get("config_hash") == digest]
    target = _target(config)
    same_set = (
        [row for row in rows if _target(row.get("config", {})) == target]
        if target in HELD_OUT_TARGETS
        else []
    )
    if earlier and not force:
        last = earlier[-1]
        raise TestSpendError(
            f"test split already spent for this config ({digest}): "
            f"label {last.get('label')!r} on {last.get('date')}. "
            "Pass --force-respend to spend it again (the row is marked forced)."
        )
    if same_set and not force:
        last = same_set[-1]
        raise TestSpendError(
            f"held-out set {target!r} is spent once and was already spent under label "
            f"{last.get('label')!r} on {last.get('date')} (config {last.get('config_hash')}). "
            "A different config does not reopen it. Pass --force-respend only if the person "
            "asked for it; the row is marked forced."
        )
    row = {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "label": label,
        "config_hash": digest,
        "config": config,
        "forced": bool(earlier or same_set) and force,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    return row
