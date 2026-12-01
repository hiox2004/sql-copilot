"""Run every model the same way: the pre-fine-tune baseline harness (docs/results/017).

Usage (database up, nothing on 127.0.0.1:8080, eval frozen):
    python scripts/run_model_matrix.py                         # both default models, dev twice
    python scripts/run_model_matrix.py --include-test     # + one test run per model (spends test)
    python scripts/run_model_matrix.py --model tuned=models/x/tuned-Q4_K_M.gguf   # adds a model
    python scripts/run_model_matrix.py --only qwen3-4b --limit 3                  # dry run

Per model: start llama-server (same flags as scripts/start_llama.sh), wait for /health, run
run_baseline.py (--mode retrieved, prompt as in the code, no repair) for each run, sample peak
VRAM with nvidia-smi during each run, stop the server. Then compare_runs.py for every pair of
models and for the two dev runs of each model (the noise floor).

Refuses to start if eval/FROZEN.json does not match (scripts/freeze_eval.py --check) or if
something already answers on 127.0.0.1:8080.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import shlex
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import freeze_eval

from t2sql.core.test_ledger import TestSpendError, check_and_record
from t2sql.generation.prompt import PROMPT_VERSION

REPO_ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = REPO_ROOT / "eval" / "results"
SERVER_EXE = REPO_ROOT / "tools" / "llama.cpp" / "b12175" / "llama-server.exe"
PORT = 8080
HEALTH_URL = f"http://127.0.0.1:{PORT}/health"
HEALTH_TIMEOUT_S = 180
DEFAULT_MODELS = {
    "qwen3-4b": "models/qwen3-4b-instruct-2507/*Q4_K_M.gguf",
    "qwen2.5-coder-1.5b": "models/qwen2.5-coder-1.5b-instruct/*q4_k_m.gguf",
}
RUN_SPLIT = {"dev1": "dev", "dev2": "dev", "test": "test"}


@dataclass(frozen=True)
class Model:
    label: str
    path: Path


@dataclass
class RunResult:
    run: str
    json_path: Path
    peak_mib: int | None


class Hooks:
    """Everything that touches the machine. Unit tests replace these with fakes."""

    def server_answers(self) -> bool:
        try:
            urllib.request.urlopen(HEALTH_URL, timeout=2).close()
            return True
        except urllib.error.HTTPError:
            return True  # something answered (e.g. 503 while loading): port is taken
        except OSError:
            return False

    def start_server(self, model: Path, label: str):
        ctx = os.environ.get("CTX", "4096")  # same default as scripts/start_llama.sh
        extra = shlex.split(os.environ.get("LLAMA_EXTRA", ""))
        cmd = [
            str(SERVER_EXE),
            "-m",
            str(model),
            "-ngl",
            "99",
            "-c",
            ctx,
            *extra,
            "--host",
            "127.0.0.1",
            "--port",
            str(PORT),
        ]
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        log = open(RESULTS_DIR / f"matrix_{label}_server.log", "w", encoding="utf-8")
        return subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)

    def wait_healthy(self, proc) -> None:
        deadline = time.monotonic() + HEALTH_TIMEOUT_S
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"llama-server exited early (code {proc.returncode})")
            try:
                with urllib.request.urlopen(HEALTH_URL, timeout=2) as resp:
                    if resp.status == 200:
                        return
            except (urllib.error.URLError, OSError):
                pass
            time.sleep(1)
        raise RuntimeError(f"llama-server not healthy after {HEALTH_TIMEOUT_S} s")

    def stop_server(self, proc) -> None:
        subprocess.run(["taskkill", "/IM", "llama-server.exe", "/F"], capture_output=True)
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()

    def run_eval(self, argv: list[str]) -> tuple[int, int | None]:
        """Run run_baseline.py while sampling nvidia-smi memory.used; returns (rc, peak MiB)."""
        peak: list[int] = []
        stop = threading.Event()

        def sample() -> None:
            while not stop.is_set():
                out = subprocess.run(
                    ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                    capture_output=True,
                    text=True,
                )
                if out.returncode == 0 and out.stdout.strip():
                    peak.append(int(out.stdout.split()[0]))
                stop.wait(0.5)

        sampler = threading.Thread(target=sample, daemon=True)
        sampler.start()
        try:
            rc = subprocess.run([sys.executable, *argv], cwd=REPO_ROOT).returncode
        finally:
            stop.set()
            sampler.join(timeout=5)
        return rc, (max(peak) if peak else None)

    def record_test_spend(self, config: dict, label: str, *, force: bool) -> None:
        """Write one test-split spend to the ledger (raises TestSpendError when refused)."""
        check_and_record(config, label, force=force)

    def compare(self, a: Path, b: Path, split: str) -> str:
        out = subprocess.run(
            [sys.executable, "scripts/compare_runs.py", str(a), str(b), "--split", split],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return out.stdout + out.stderr


def resolve_models(extra: list[str], only: list[str] | None) -> list[Model]:
    """Default models plus --model label=path entries; --only keeps just the named labels."""
    specs = dict(DEFAULT_MODELS)
    models: dict[str, Path] = {}
    for label, pattern in specs.items():
        hits = sorted(glob.glob(str(REPO_ROOT / pattern)))
        if len(hits) != 1:
            raise SystemExit(f"{label}: expected one GGUF for {pattern}, found {len(hits)}")
        models[label] = Path(hits[0])
    for item in extra:
        if "=" not in item:
            raise SystemExit(f"--model needs label=path, got {item!r}")
        label, path = item.split("=", 1)
        p = Path(path)
        p = p if p.is_absolute() else REPO_ROOT / p
        if not p.is_file():
            raise SystemExit(f"--model {label}: no such file {p}")
        models[label] = p
    if only:
        missing = [o for o in only if o not in models]
        if missing:
            raise SystemExit(f"--only names unknown model(s): {missing}")
        models = {k: v for k, v in models.items() if k in only}
    return [Model(label, path) for label, path in models.items()]


def run_name_list(include_test: bool) -> list[str]:
    return ["dev1", "dev2"] + (["test"] if include_test else [])


def test_spend_config(model: Model) -> dict:
    """Ledger config for a test run of this model; must match run_baseline.py's own config."""
    return {
        "model": model.path.name,
        "prompt_version": PROMPT_VERSION,
        "mode": "retrieved",
        "repair": False,
        "retries": 0,
        "prerepair": False,
        "split": "test",
        "examples": 0,
        "value_hints": False,
        "constrained_json": False,
    }


def run_one(
    model: Model,
    run: str,
    hooks: Hooks,
    *,
    limit: int = 0,
    results_dir: Path | None = None,
) -> RunResult:
    """One run_baseline.py pass for an already-running server; annotates its JSON."""
    results_dir = results_dir or RESULTS_DIR
    label = f"matrix_{model.label}_{run}"
    argv = [
        "scripts/run_baseline.py",
        "--mode",
        "retrieved",
        "--split",
        RUN_SPLIT[run],
        "--label",
        label,
        "--model-file",
        model.path.name,
    ]
    if RUN_SPLIT[run] == "test":
        # main() already wrote this spend to the ledger; run_baseline must not write it again.
        argv.append("--spend-recorded")
    if limit:
        argv += ["--limit", str(limit)]
    rc, peak = hooks.run_eval(argv)
    json_path = results_dir / f"{label}.json"
    if rc != 0 or not json_path.exists():
        raise RuntimeError(f"run {label} failed (rc={rc})")
    data = json.loads(json_path.read_text(encoding="utf-8"))
    data["summary"]["matrix"] = {
        "model": model.label,
        "model_file": model.path.name,
        "run": run,
        "vram_peak_mib": peak,
        "server_ctx": int(os.environ.get("CTX", "4096")),
        "frozen_sha256": _frozen_digest(),
        "code": freeze_eval.provenance(),
        "limit": limit,
    }
    json_path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    return RunResult(run=run, json_path=json_path, peak_mib=peak)


def _frozen_digest() -> str:
    return hashlib.sha256(freeze_eval.FROZEN_PATH.read_bytes()).hexdigest()


def run_model(
    model: Model,
    runs: list[str],
    hooks: Hooks,
    *,
    limit: int = 0,
    results_dir: Path | None = None,
) -> dict[str, RunResult]:
    results_dir = results_dir or RESULTS_DIR
    proc = hooks.start_server(model.path, model.label)
    try:
        hooks.wait_healthy(proc)
        return {r: run_one(model, r, hooks, limit=limit, results_dir=results_dir) for r in runs}
    finally:
        hooks.stop_server(proc)


def _row(model: Model, run: str, data: dict, peak: int | None, noise: str) -> str:
    s = data["summary"]
    lat = s["latency_s"]
    return (
        f"| {model.label} | {run} | {s['split']} | {s['n']} | {s['execution_accuracy_pct']} | "
        f"{s['executes_pct']} | {round(100 - s['json_valid_pct'], 1)} | {lat['p50']} | "
        f"{lat['p95']} | {peak if peak is not None else 'n/a'} | {noise} |"
    )


def _provenance_line(models: list[Model], results: dict[str, dict[str, RunResult]]) -> str:
    first = next(iter(results.values()))["dev1"].json_path
    matrix = json.loads(first.read_text(encoding="utf-8"))["summary"]["matrix"]
    code = matrix.get("code", {})
    dirty = code.get("dirty_code_files") or []
    state = "DIRTY (uncommitted edits: " + ", ".join(dirty) + ")" if dirty else "clean"
    return f"git {code.get('git_commit', 'unknown')[:12]}, code files {state}"


def build_summary(
    models: list[Model],
    results: dict[str, dict[str, RunResult]],
    comparisons: list[tuple[str, str]],
    hooks: Hooks,
    *,
    results_dir: Path | None = None,
) -> str:
    results_dir = results_dir or RESULTS_DIR
    lines = [
        f"# Model matrix ({datetime.now(UTC).isoformat(timespec='seconds')})",
        "",
        f"Frozen eval sha256: `{_frozen_digest()[:16]}...` (eval/FROZEN.json). "
        "Retrieved context, no repair, default temperature.",
        "",
        "Code: " + _provenance_line(models, results),
        "",
        "| model | run | split | n | accuracy % | executes % | JSON failure % | p50 s | p95 s "
        "| peak MiB | noise delta (dev2 - dev1, pts) |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for model in models:
        runs = results[model.label]
        dev1 = json.loads(runs["dev1"].json_path.read_text(encoding="utf-8"))["summary"]
        for run, res in runs.items():
            data = json.loads(res.json_path.read_text(encoding="utf-8"))
            noise = "-"
            if run == "dev2":
                delta = data["summary"]["execution_accuracy_pct"] - dev1["execution_accuracy_pct"]
                noise = f"{delta:+.1f}"
            lines.append(_row(model, run, data, res.peak_mib, noise))
    lines += ["", "## Paired comparisons (scripts/compare_runs.py)", ""]
    for name_a, name_b, split in comparisons:
        out = hooks.compare(results_dir / f"{name_a}.json", results_dir / f"{name_b}.json", split)
        lines += [f"### {name_a} vs {name_b}", "", "```text", out.rstrip(), "```", ""]
    return "\n".join(lines) + "\n"


def code_warnings(plan: list[tuple[str, str, str]], results_dir: Path | None = None) -> list[str]:
    """Every compared pair whose runs were produced by different code (or lack provenance)."""
    results_dir = results_dir or RESULTS_DIR
    warnings: list[str] = []
    for name_a, name_b, _split in plan:
        meta = []
        for name in (name_a, name_b):
            data = json.loads((results_dir / f"{name}.json").read_text(encoding="utf-8"))
            meta.append(data["summary"].get("matrix", {}).get("code"))
        for line in freeze_eval.code_mismatch(meta[0], meta[1], name_a, name_b):
            warnings.append(f"{name_a} vs {name_b}: {line}")
    return warnings


def comparison_plan(models: list[Model], runs: list[str]) -> list[tuple[str, str, str]]:
    """(run A, run B, split) names: dev noise floor per model, then each model pair per run."""
    plan: list[tuple[str, str, str]] = []
    for m in models:
        if "dev1" in runs and "dev2" in runs:
            plan.append((f"matrix_{m.label}_dev1", f"matrix_{m.label}_dev2", "dev"))
    for i, a in enumerate(models):
        for b in models[i + 1 :]:
            for run in runs:
                plan.append((f"matrix_{a.label}_{run}", f"matrix_{b.label}_{run}", RUN_SPLIT[run]))
    return plan


def main(argv: list[str] | None = None, hooks: Hooks | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", action="append", default=[], metavar="LABEL=PATH")
    parser.add_argument("--only", action="append", default=None, metavar="LABEL")
    parser.add_argument("--include-test", action="store_true", help="also one test-split run")
    parser.add_argument("--limit", type=int, default=0, help="first N items (dry runs only)")
    parser.add_argument(
        "--strict", action="store_true", help="exit 4 if any compared runs used different code"
    )
    parser.add_argument(
        "--force-respend",
        action="store_true",
        help="spend the test split again for models already spent (row marked forced)",
    )
    args = parser.parse_args(argv)
    hooks = hooks or Hooks()

    problems = freeze_eval.check()
    if problems:
        print("REFUSING: eval is not frozen-clean (python scripts/freeze_eval.py --check):")
        for line in problems:
            print(f"  - {line}")
        return 2
    if hooks.server_answers():
        print(f"REFUSING: something already answers on 127.0.0.1:{PORT}. Stop it first.")
        return 3

    models = resolve_models(args.model, args.only)
    runs = run_name_list(args.include_test)
    if "test" in runs:
        # Ledger first, before any server starts: a refused model stops the whole matrix.
        for model in models:
            try:
                hooks.record_test_spend(
                    test_spend_config(model),
                    f"matrix_{model.label}_test",
                    force=args.force_respend,
                )
            except TestSpendError as exc:
                print(f"REFUSING ({model.label}): {exc}", file=sys.stderr)
                return 5
    results: dict[str, dict[str, RunResult]] = {}
    for model in models:
        print(f"== {model.label}: {model.path.name}", flush=True)
        results[model.label] = run_model(model, runs, hooks, limit=args.limit)
        for res in results[model.label].values():
            print(f"   {res.run}: {res.json_path.name} peak={res.peak_mib} MiB", flush=True)

    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    summary_path = RESULTS_DIR / f"matrix_summary_{stamp}.md"
    plan = comparison_plan(models, runs)
    warnings = code_warnings(plan)
    if warnings:
        banner = [
            "!" * 78,
            "WARNING: COMPARED RUNS USED DIFFERENT CODE. DO NOT TRUST THESE DELTAS.",
        ]
        banner += [f"!  {w}" for w in warnings] + ["!" * 78]
        print("\n".join(banner), file=sys.stderr)
    text = build_summary(models, results, plan, hooks)
    if warnings:
        head = ["> **WARNING: compared runs used different code**", ""]
        text = "\n".join(head + [f"> - {w}" for w in warnings]) + "\n\n" + text
    summary_path.write_text(text, encoding="utf-8")
    print(text)
    print(f"wrote {summary_path}")
    if warnings and args.strict:
        print("REFUSING (--strict): code differs between compared runs.", file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
