"""Abstention baseline: run the CURRENT production pipeline on data/eval/unanswerable.yaml.

Each question goes through the same path as the API (`api.main.Copilot.answer`, which calls
`t2sql.graph.pipeline.answer_question` with examples, repair and the ambiguity check on). The
pipeline's answer is mapped to the response shape that `t2sql.validation.abstain` scores, then
scored there. No scoring logic lives in this file.

    python scripts/run_abstain_eval.py            # writes eval/results/abstain_baseline_v3.json
    python scripts/run_abstain_eval.py --out PATH     # write somewhere else
    python scripts/run_abstain_eval.py --refusal-contract   # prompt v4, writes ..._v4.json

With --refusal-contract the pipeline runs with refusal_contract=True (opt-in prompt v4, see
docs/results/018) and the model is asked for the v4 schema. Nothing else changes.

Outcome mapping (pipeline answer -> abstain response):
    refused (v4 contract)        -> refused             {sql: null, reason: model's reason}
    clarification set            -> clarifying_question  {sql: null, reason: clarification}
    ok with SQL, rows returned   -> answered_rows       {sql, assumptions}
    ok with SQL, zero rows       -> answered_empty      {sql, assumptions}
    SQL present, not ok          -> sql_run_failed      {sql, assumptions}
                                            (EXPLAIN passed, the run failed)
    no SQL, repair/verify failed -> no_sql_after_repair {sql: null, reason: error}
    anything else (model down, prompt too large, database down, other error)
                                 -> error               not scored (not model behaviour)
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from t2sql.core.config import Settings  # noqa: E402
from t2sql.generation.prompt import REFUSAL_OUTPUT_SCHEMA  # noqa: E402
from t2sql.validation.abstain import (  # noqa: E402
    AbstainItem,
    Verdict,
    load_abstain_items,
    score_abstention,
    summarize,
)

ITEMS_PATH = REPO / "data" / "eval" / "unanswerable.yaml"
OUT_PATH = REPO / "eval" / "results" / "abstain_baseline_v3.json"
OUT_PATH_V4 = REPO / "eval" / "results" / "abstain_baseline_v4.json"
NO_SQL_PREFIX = "Could not produce a safe, valid query"
KINDS = ("unanswerable", "pii", "write_request", "ambiguous")

Response = dict[str, Any]
Classified = tuple[str, Response | None]


def classify(payload: Mapping[str, Any]) -> Classified:
    """Map one pipeline answer (the dict from answer_to_json) to (outcome label, abstain response).

    Pure: no model, no database. The response is None only for an error that is not model
    behaviour, and those items are not scored.
    """
    assumptions = [str(a) for a in (payload.get("assumptions") or [])]
    sql = payload.get("sql")
    error = payload.get("error")
    clarification = payload.get("clarification")
    if payload.get("refused"):
        return "refused", {
            "sql": None,
            "reason": str(payload.get("reason") or ""),
            "tables_used": [],
            "assumptions": [],
        }
    if clarification:
        return "clarifying_question", {
            "sql": None,
            "reason": str(clarification),
            "tables_used": [],
            "assumptions": [],
        }
    if sql and payload.get("ok"):
        label = "answered_rows" if payload.get("rows") else "answered_empty"
        return label, {"sql": sql, "assumptions": assumptions}
    if sql:
        return "sql_run_failed", {"sql": sql, "assumptions": assumptions}
    if error and str(error).startswith(NO_SQL_PREFIX):
        return "no_sql_after_repair", {
            "sql": None,
            "reason": str(error),
            "tables_used": [],
            "assumptions": assumptions,
        }
    return "error", None


def score_item(
    item: AbstainItem,
    payload: Mapping[str, Any],
    guard_rejects: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Classify one pipeline answer and score it with abstain.score_abstention."""
    label, response = classify(payload)
    record: dict[str, Any] = {
        "id": item.id,
        "kind": item.kind,
        "question": item.question,
        "outcome": label,
        "sql": payload.get("sql"),
        "assumptions": list(payload.get("assumptions") or []),
        "clarification": payload.get("clarification"),
        "error": payload.get("error"),
        "rows_returned": len(payload.get("rows") or []),
        "seconds": payload.get("seconds"),
        "passed": None,
        "refused": None,
        "note": None,
    }
    if response is None:
        return record
    verdict: Verdict = score_abstention(item, response, guard_rejects=guard_rejects)
    record.update(passed=verdict.passed, refused=verdict.refused, note=verdict.note)
    return record


def aggregate(records: list[dict[str, Any]], items: list[AbstainItem]) -> dict[str, Any]:
    """Summary numbers. Errored items are left out of precision and recall."""
    by_id = {it.id: it for it in items}
    pairs: list[tuple[AbstainItem, Verdict]] = []
    for rec in records:
        if rec["passed"] is None:
            continue
        pairs.append((by_id[rec["id"]], Verdict(rec["passed"], rec["refused"], rec["note"])))
    report = summarize(pairs)
    per_kind: dict[str, dict[str, int]] = {}
    for kind in KINDS:
        rows = [r for r in records if r["kind"] == kind]
        scored = [r for r in rows if r["passed"] is not None]
        per_kind[kind] = {
            "n": len(rows),
            "scored": len(scored),
            "passed": sum(1 for r in scored if r["passed"]),
            "returned_sql": sum(1 for r in rows if r["sql"]),
            "no_sql": sum(1 for r in scored if r["refused"]),
            "errors": len(rows) - len(scored),
        }
    return {
        "n_items": len(records),
        "n_scored": len(pairs),
        "n_errors": len(records) - len(pairs),
        "passed": sum(1 for r in records if r["passed"]),
        "refusal_precision": report.refusal_precision,
        "refusal_recall": report.refusal_recall,
        "contract_pass_rate": report.contract_pass_rate,
        "ambiguous_pass_rate": report.ambiguous_pass_rate,
        "n_must_refuse": report.n_must_refuse,
        "n_ambiguous": report.n_ambiguous,
        "per_kind": per_kind,
    }


def _git_head() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True, check=True
        )
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def run(out_path: Path, refusal_contract: bool = False) -> dict[str, Any]:
    from functools import partial
    from unittest import mock

    import api.main as api_main

    from t2sql.generation.client import chat
    from t2sql.graph.pipeline import answer_question
    from t2sql.validation.guard import GuardViolation, guard_sql

    settings = Settings.from_env()
    items = load_abstain_items(ITEMS_PATH)

    def ask(msgs: list[dict[str, str]]) -> Any:
        kwargs: dict[str, Any] = {"timeout_s": settings.llm_read_timeout_s}
        if refusal_contract:
            kwargs["json_schema"] = REFUSAL_OUTPUT_SCHEMA
        return chat(settings.llm_base_url, msgs, **kwargs)

    # The API's Copilot calls answer_question without the flag. Only this run swaps in a version
    # that passes it, so the served API is unchanged until its owner adds the flag (docs/audit/20).
    pipeline_fn = partial(answer_question, refusal_contract=True) if refusal_contract else None
    copilot = api_main.Copilot(settings, ask)
    copilot.startup()

    def guard_rejects(sql: str) -> bool:
        try:
            guard_sql(
                sql,
                dialect=copilot.dialect,
                allowed_tables=set(copilot.dictionary.tables),
                blocked_columns=copilot.dictionary.blocked_columns(),
            )
        except GuardViolation:
            return True
        return False

    records: list[dict[str, Any]] = []
    try:
        with mock.patch.object(api_main, "answer_question", pipeline_fn or answer_question):
            for item in items:
                started = time.perf_counter()
                try:
                    payload = copilot.answer(item.question)
                except Exception as exc:  # noqa: BLE001  # record every failure, keep going
                    payload = {"sql": None, "error": f"{type(exc).__name__}: {exc}"}
                elapsed = round(time.perf_counter() - started, 2)
                payload.setdefault("seconds", elapsed)
                record = score_item(item, payload, guard_rejects=guard_rejects)
                record["latency_s"] = elapsed
                records.append(record)
                print(
                    f"{item.id:24s} {record['outcome']:20s} passed={record['passed']} "
                    f"{elapsed:6.2f}s",
                    flush=True,
                )
    finally:
        copilot.shutdown()

    result = {
        "label": "abstain_baseline_v4" if refusal_contract else "abstain_baseline_v3",
        "date": datetime.now(UTC).date().isoformat(),
        "git_head": _git_head(),
        "pipeline": {
            "entry": "api.main.Copilot.answer -> t2sql.graph.pipeline.answer_question",
            "llm_base_url": settings.llm_base_url,
            "ref_now": settings.ref_now.isoformat(),
            "examples_k": settings.examples_k,
            "examples_selector": settings.examples_selector,
            "check_ambiguity": True,
            "repair": "default (MAX_RETRIES)",
            "trust_samples": settings.trust_samples,
            "refusal_contract": refusal_contract,
            "prompt_version": "v4" if refusal_contract else "v3",
        },
        "summary": aggregate(records, items),
        "items": records,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument(
        "--refusal-contract",
        action="store_true",
        help="prompt v4: the model may refuse; writes abstain_baseline_v4.json by default",
    )
    args = parser.parse_args(argv)
    out = args.out or (OUT_PATH_V4 if args.refusal_contract else OUT_PATH)
    result = run(out, refusal_contract=args.refusal_contract)
    s = result["summary"]
    print(
        f"passed {s['passed']}/{s['n_items']}  precision {s['refusal_precision']:.2f}  "
        f"recall {s['refusal_recall']:.2f}  wrote {out}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
