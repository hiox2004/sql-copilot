"""Serving benchmark: how fast and how reliable is the model server for "answer + 3 trust samples"?

Measures, on a seeded sample of DEV questions only (never test, hard or northwind):
  first_answer   seconds from question start until the greedy reply is back
                 (the answer the user sees)
  trust_done     seconds from question start until all sample replies are back (greedy + samples)
  failure        a sample that errored (HTTP/transport), was cut off at max_tokens,
                 or had no JSON SQL
  vram           GPU memory used, sampled every 0.5 s during the run (peak), plus the idle value

The prompt is built exactly as scripts/run_consistency_eval.py builds it for the v4 run (prompt v4,
refusal contract, K=3 hybrid examples, same store). Nothing is executed against the database except
schema introspection, so the numbers are serving numbers, not SQL numbers.

Modes:
  parallel    the 3 samples are sent at once (needs server slots >= 3)
  sequential  the 3 samples are sent one after another; the prompt cache should make the 2nd and 3rd
              cheap (the prompt is identical; prompt_n in the timings shows the tokens
              actually read)

Usage (DB and llama-server up, venv active):
    python scripts/bench_serving.py --setup a --mode parallel
    python scripts/bench_serving.py --setup c --mode sequential --questions 30

Output: eval/results/serving_<setup>.json (summary + per-question records).
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import psycopg  # noqa: E402
import run_rag_eval as rre  # noqa: E402

from t2sql.core.config import REPO_ROOT, Settings  # noqa: E402
from t2sql.core.profile import load_profile  # noqa: E402
from t2sql.dialects import get_dialect  # noqa: E402
from t2sql.generation.client import _post, parse_model_json  # noqa: E402
from t2sql.generation.prompt import MAX_EXAMPLES, REFUSAL_OUTPUT_SCHEMA, build_messages  # noqa: E402
from t2sql.retrieval.context import render_context  # noqa: E402
from t2sql.retrieval.dictionary import load_dictionary  # noqa: E402
from t2sql.retrieval.examples import load_training_jsonl  # noqa: E402
from t2sql.retrieval.retrieve import select_tables_with_reason  # noqa: E402
from t2sql.validation.golden import load_all_golden  # noqa: E402
from t2sql.validation.splits import split_of  # noqa: E402

DEFAULT_STORE = REPO_ROOT / "data" / "training" / "examples_b1.jsonl"
RESULTS = REPO_ROOT / "eval" / "results"
SAMPLE_SEED = 20261201
SAMPLE_INTERVAL_S = 0.5
TARGET_FIRST_ANSWER_P95_S = 10.0
TARGET_TRUST_DONE_P95_S = 20.0
TARGET_FAILURE_RATE = 0.02
FAILED = ("http", "truncated", "no_json")


def percentile(values: Sequence[float], q: float) -> float | None:
    """Nearest-rank percentile (q in 0..100). None for an empty list."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, -(-len(ordered) * q // 100))  # ceil(n * q / 100), at least 1
    return float(ordered[int(rank) - 1])


def parse_nvidia_smi_mib(text: str) -> int | None:
    """First GPU's used memory in MiB from `nvidia-smi` memory.used (csv, no header)."""
    for line in text.splitlines():
        line = line.strip()
        if line.isdigit():
            return int(line)
    return None


def gpu_used_mib() -> int | None:
    try:
        out = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.used",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_nvidia_smi_mib(out)


def gpu_temp_c() -> int | None:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout
        return int(out.strip().splitlines()[0])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def cool_gpu(start_at: int = 80, resume_at: int = 65) -> None:
    """Laptop safety: before a question, wait (no requests) while the GPU is at or
    above start_at C."""
    temp = gpu_temp_c()
    if temp is None or temp < start_at:
        return
    print(f"GPU at {temp} C: pausing until <= {resume_at} C", flush=True)
    while temp is not None and temp > resume_at:
        time.sleep(15)
        temp = gpu_temp_c()
    print(f"GPU back to {temp} C: resuming", flush=True)


class VramSampler:
    """Background thread that records GPU memory used every SAMPLE_INTERVAL_S seconds."""

    def __init__(self) -> None:
        self.samples: list[int] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            used = gpu_used_mib()
            if used is not None:
                self.samples.append(used)
            self._stop.wait(SAMPLE_INTERVAL_S)

    def __enter__(self) -> VramSampler:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def summary(self) -> dict[str, Any]:
        return {
            "peak_mib": max(self.samples) if self.samples else None,
            "mean_mib": round(statistics.fmean(self.samples), 1) if self.samples else None,
            "n_samples": len(self.samples),
        }


def call(
    base_url: str, messages: list[dict[str, str]], temperature: float, max_tokens: int
) -> dict[str, Any]:
    """One chat call through the shared HTTP helper.

    Returns text, finish reason, timings, errors.
    """
    body: dict[str, Any] = {
        "model": "local",
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "response_format": {"type": "json_object", "schema": REFUSAL_OUTPUT_SCHEMA},
    }
    started = time.perf_counter()
    try:
        status, payload = _post(base_url, body, 120.0, 3.0)
    except Exception as exc:  # noqa: BLE001  (any transport or server error is a failure here)
        return {
            "ok": False,
            "error": f"transport: {type(exc).__name__}",
            "seconds": time.perf_counter() - started,
        }
    seconds = time.perf_counter() - started
    if status != 200 or payload is None:
        return {"ok": False, "error": f"http {status}", "seconds": seconds}
    choice = payload["choices"][0]
    timings = payload.get("timings") or {}
    return {
        "ok": True,
        "text": choice["message"]["content"],
        "finish_reason": choice.get("finish_reason"),
        "seconds": seconds,
        "prompt_n": timings.get("prompt_n"),
        "prompt_ms": timings.get("prompt_ms"),
        "predicted_n": timings.get("predicted_n"),
    }


def classify(reply: dict[str, Any]) -> str:
    """ok, http (error), truncated (cut off at max_tokens) or no_json (no usable SQL)."""
    if not reply["ok"]:
        return "http"
    if reply.get("finish_reason") == "length":
        return "truncated"
    data = parse_model_json(reply["text"], allow_refusal=True)
    if data is None:
        return "no_json"
    return "ok"


def build_prompts(store_path: Path, n_questions: int, examples: int, selector: str):
    """Dev questions (seeded sample) with their prompt messages, as the v4 run builds them."""
    settings = Settings.from_env()
    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    dialect = get_dialect(profile.dialect)
    all_golden = load_all_golden(REPO_ROOT / "data" / "eval" / "golden")
    dev = sorted((g for g in all_golden if split_of(g.template) == "dev"), key=lambda g: g.id)
    chosen = random.Random(SAMPLE_SEED).sample(dev, min(n_questions, len(dev)))
    store = rre.prepare_store(load_training_jsonl(store_path), "dev", all_golden)
    prompts = []
    with psycopg.connect(settings.ro_dsn) as conn:
        schema = dialect.introspect(conn, profile.schema_name)
    for item in chosen:
        picked, fallback = select_tables_with_reason(item.question, schema, dictionary)
        tables = set(picked) or None
        context = render_context(schema, dictionary, settings.ref_now, tables, catalog=fallback)
        shown = rre.select_examples_for(
            selector, store, item.question, sorted(tables or ()), examples
        )
        messages = build_messages(
            item.question, context, settings.ref_now, shown or None, refusal_contract=True
        )
        prompts.append({"id": item.id, "messages": messages})
    return settings.llm_base_url, prompts


def run_question(
    base_url: str, prompt: dict[str, Any], mode: str, n_samples: int, max_tokens: int
) -> dict[str, Any]:
    started = time.perf_counter()
    greedy = call(base_url, prompt["messages"], 0.0, max_tokens)
    first_answer = time.perf_counter() - started
    greedy_status = classify(greedy) if greedy["ok"] else "http"
    samples_started = time.perf_counter()
    if mode == "parallel":
        with ThreadPoolExecutor(max_workers=n_samples) as pool:
            replies = list(
                pool.map(
                    lambda _: call(base_url, prompt["messages"], 0.7, max_tokens), range(n_samples)
                )
            )
    else:
        replies = [call(base_url, prompt["messages"], 0.7, max_tokens) for _ in range(n_samples)]
    samples_done = time.perf_counter() - samples_started
    trust_done = time.perf_counter() - started
    sample_records = []
    for reply in replies:
        status = classify(reply)
        sample_records.append(
            {
                "status": status,
                "error": reply.get("error"),
                "seconds": round(reply["seconds"], 2),
                "prompt_n": reply.get("prompt_n"),
                "predicted_n": reply.get("predicted_n"),
            }
        )
    return {
        "id": prompt["id"],
        "greedy_status": greedy_status,
        "first_answer_s": round(first_answer, 2),
        "samples_done_s": round(samples_done, 2),
        "trust_done_s": round(trust_done, 2),
        "greedy_prompt_n": greedy.get("prompt_n"),
        "samples": sample_records,
    }


def summarize(
    records: list[dict[str, Any]], vram: dict[str, Any], vram_idle: int | None, cfg: dict[str, Any]
) -> dict[str, Any]:
    sample_list = [s for r in records for s in r["samples"]]
    total = len(sample_list)
    failed = sum(1 for s in sample_list if s["status"] in FAILED)
    by_status: dict[str, int] = {}
    for s in sample_list:
        by_status[s["status"]] = by_status.get(s["status"], 0) + 1
    first = [r["first_answer_s"] for r in records]
    trust = [r["trust_done_s"] for r in records]
    p95_first = percentile(first, 95)
    p95_trust = percentile(trust, 95)
    failure_rate = round(failed / total, 4) if total else None
    greedy_failed = sum(1 for r in records if r["greedy_status"] != "ok")
    return {
        "config": cfg,
        "n_questions": len(records),
        "first_answer_s": {
            "p50": percentile(first, 50),
            "p95": p95_first,
            "mean": round(statistics.fmean(first), 2) if first else None,
        },
        "trust_done_s": {
            "p50": percentile(trust, 50),
            "p95": p95_trust,
            "mean": round(statistics.fmean(trust), 2) if trust else None,
        },
        "samples": total,
        "sample_failures": failed,
        "sample_failure_rate": failure_rate,
        "by_status": dict(sorted(by_status.items())),
        "greedy_not_ok": greedy_failed,
        "vram_idle_mib": vram_idle,
        "vram_during_run": vram,
        "targets_met": {
            "p95_first_answer_under_10s": p95_first is not None
            and p95_first < TARGET_FIRST_ANSWER_P95_S,
            "p95_trust_done_under_20s": p95_trust is not None
            and p95_trust < TARGET_TRUST_DONE_P95_S,
            "failure_rate_under_2pct": failure_rate is not None
            and failure_rate < TARGET_FAILURE_RATE,
        },
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "--setup",
        required=True,
        help="label, e.g. a, b, c (file: eval/results/serving_<setup>.json)",
    )
    p.add_argument("--mode", choices=["parallel", "sequential"], required=True)
    p.add_argument("--questions", type=int, default=30, help="dev questions (seeded sample)")
    p.add_argument("--samples", type=int, default=3)
    p.add_argument("--max-tokens", type=int, default=512)
    p.add_argument("--examples", type=int, default=3, help=f"examples per prompt, 0-{MAX_EXAMPLES}")
    p.add_argument("--selector", default="hybrid")
    p.add_argument("--store", type=Path, default=DEFAULT_STORE)
    p.add_argument(
        "--notes", default="", help="free text stored with the summary (server flags etc.)"
    )
    p.add_argument("--out", type=Path, default=None)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not 1 <= args.samples <= 10:
        raise SystemExit("--samples must be between 1 and 10")
    store_path = args.store if args.store.is_absolute() else REPO_ROOT / args.store
    base_url, prompts = build_prompts(store_path, args.questions, args.examples, args.selector)
    cfg = {
        "setup": args.setup,
        "mode": args.mode,
        "questions": len(prompts),
        "samples": args.samples,
        "max_tokens": args.max_tokens,
        "examples": args.examples,
        "selector": args.selector,
        "sample_seed": SAMPLE_SEED,
        "split": "dev",
        "notes": args.notes,
    }
    vram_idle = gpu_used_mib()
    records = []
    with VramSampler() as sampler:
        for n, prompt in enumerate(prompts, 1):
            cool_gpu()
            rec = run_question(base_url, prompt, args.mode, args.samples, args.max_tokens)
            records.append(rec)
            print(
                f"[{n}/{len(prompts)}] {rec['id']}: first {rec['first_answer_s']:.1f}s "
                f"trust {rec['trust_done_s']:.1f}s greedy={rec['greedy_status']} "
                f"samples={[s['status'] for s in rec['samples']]}",
                flush=True,
            )
    summary = summarize(records, sampler.summary(), vram_idle, cfg)
    summary["date"] = datetime.now(UTC).isoformat(timespec="seconds")
    out = args.out or RESULTS / f"serving_{args.setup}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"summary": summary, "items": records}, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                k: summary[k]
                for k in (
                    "first_answer_s",
                    "trust_done_s",
                    "sample_failure_rate",
                    "by_status",
                    "vram_during_run",
                    "targets_met",
                )
            },
            indent=2,
        )
    )
    print(f"wrote {out}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
