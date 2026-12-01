"""Unit tests for the pure parts of scripts/bench_serving.py (no server, no GPU, no database)."""

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def bench():
    spec = importlib.util.spec_from_file_location(
        "bench_serving", REPO / "scripts" / "bench_serving.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_percentile_nearest_rank(bench):
    values = [float(v) for v in range(1, 21)]  # 1..20
    assert bench.percentile(values, 50) == 10.0
    assert bench.percentile(values, 95) == 19.0
    assert bench.percentile([3.5], 95) == 3.5
    assert bench.percentile([], 95) is None


def test_percentile_ignores_input_order(bench):
    assert bench.percentile([9.0, 1.0, 5.0], 50) == 5.0


def test_parse_nvidia_smi_first_gpu(bench):
    assert bench.parse_nvidia_smi_mib("3226\n") == 3226
    assert bench.parse_nvidia_smi_mib("  202 \n") == 202
    assert bench.parse_nvidia_smi_mib("") is None
    assert bench.parse_nvidia_smi_mib("[N/A]\n") is None


def test_classify_reply(bench):
    ok = {"ok": True, "text": '{"sql": "SELECT 1", "assumptions": []}', "finish_reason": "stop"}
    assert bench.classify(ok) == "ok"
    cut = {"ok": True, "text": '{"sql": "SELECT', "finish_reason": "length"}
    assert bench.classify(cut) == "truncated"
    bad = {"ok": True, "text": "not json at all", "finish_reason": "stop"}
    assert bench.classify(bad) == "no_json"
    err = {"ok": False, "error": "http 500"}
    assert bench.classify(err) == "http"


def test_summarize_counts_failures_and_targets(bench):
    def rec(first, trust, statuses):
        return {
            "greedy_status": "ok",
            "first_answer_s": first,
            "trust_done_s": trust,
            "samples": [{"status": s} for s in statuses],
        }

    records = [rec(4.0, 9.0, ["ok", "ok", "ok"]), rec(6.0, 12.0, ["ok", "http", "ok"])]
    cfg = {"setup": "test"}
    out = bench.summarize(records, {"peak_mib": 3000}, 200, cfg)
    assert out["samples"] == 6
    assert out["sample_failures"] == 1
    assert out["sample_failure_rate"] == round(1 / 6, 4)
    assert out["by_status"] == {"http": 1, "ok": 5}
    assert out["targets_met"] == {
        "p95_first_answer_under_10s": True,
        "p95_trust_done_under_20s": True,
        "failure_rate_under_2pct": False,
    }


def test_no_backslash_b_in_script(bench):
    # Guard against the tool-transport bug described in tests/unit/test_no_control_chars.py.
    text = (REPO / "scripts" / "bench_serving.py").read_bytes()
    assert bytes([8]) not in text
