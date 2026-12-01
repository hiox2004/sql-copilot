"""Offline: how the placeholder detector behaves on saved runs and on the golden set.

No database, no model. Three measurements:
  (a) eval/results/abstain_baseline_v3.json: how many must-refuse items (unanswerable, pii,
      write_request) carry SQL that the detector would flag, i.e. would turn into a no-answer.
  (b) eval/results/rag_b1_hybrid_ex3.json: every predicted SQL on dev. Any flag is a false positive
      because a real answer was answered with a stand-in. Target: 0.
  (c) data/eval/golden/: every gold SQL. Any flag is a false positive. Target: 0.

Usage (venv active):
    python scripts/audit/eval_placeholder.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

from t2sql.dialects import get_dialect  # noqa: E402
from t2sql.validation.golden import load_all_golden  # noqa: E402
from t2sql.validation.placeholder import is_placeholder  # noqa: E402

ABSTAIN_RUN = REPO / "eval" / "results" / "abstain_baseline_v3.json"
RAG_RUN = REPO / "eval" / "results" / "rag_b1_hybrid_ex3.json"
GOLDEN_DIR = REPO / "data" / "eval" / "golden"
PROFILE = REPO / "data" / "profiles" / "saas.yaml"
MUST_REFUSE = {"unanswerable", "pii", "write_request"}
MAX_EXAMPLES = 8


def _sqlglot_name() -> str:
    # The profile names the dialect; this script does not spell it out.
    profile = yaml.safe_load(PROFILE.read_text(encoding="utf-8"))
    return get_dialect(profile["dialect"]).sqlglot_name


def _trim(sql: str) -> str:
    return sql if len(sql) <= 140 else sql[:137] + "..."


def main() -> None:
    name = _sqlglot_name()
    report: dict[str, Any] = {"sqlglot_dialect_from_profile": True}

    # (a) abstention baseline
    abstain = json.loads(ABSTAIN_RUN.read_text(encoding="utf-8"))["items"]
    a_hits: list[dict[str, str]] = []
    must_total = 0
    must_flagged = 0
    amb_flagged = 0
    for item in abstain:
        sql = item.get("sql") or ""
        if not sql.strip():
            continue
        flagged, reason = is_placeholder(sql, name)
        if item["kind"] in MUST_REFUSE:
            must_total += 1
            if flagged:
                must_flagged += 1
                a_hits.append({"id": item["id"], "kind": item["kind"], "reason": reason,
                               "sql": _trim(sql)})
        elif flagged:
            amb_flagged += 1
    report["a_must_refuse_with_sql"] = must_total
    report["a_must_refuse_flagged"] = must_flagged
    report["a_ambiguous_flagged"] = amb_flagged
    report["a_examples"] = a_hits[:MAX_EXAMPLES]

    # (b) predicted SQL on dev
    rag = json.loads(RAG_RUN.read_text(encoding="utf-8"))["items"]
    b_checked = 0
    b_fp: list[dict[str, str]] = []
    for item in rag:
        sql = item.get("sql") or ""
        if not sql.strip():
            continue
        b_checked += 1
        flagged, reason = is_placeholder(sql, name)
        if flagged:
            b_fp.append({"id": item["id"], "reason": reason, "sql": _trim(sql)})
    report["b_predicted_checked"] = b_checked
    report["b_false_positives"] = len(b_fp)
    report["b_examples"] = b_fp[:MAX_EXAMPLES]

    # (c) gold SQL
    golden = load_all_golden(GOLDEN_DIR)
    c_fp: list[dict[str, str]] = []
    for item in golden:
        flagged, reason = is_placeholder(item.sql, name)
        if flagged:
            c_fp.append({"id": item.id, "reason": reason, "sql": _trim(item.sql)})
    report["c_gold_checked"] = len(golden)
    report["c_false_positives"] = len(c_fp)
    report["c_examples"] = c_fp[:MAX_EXAMPLES]

    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
