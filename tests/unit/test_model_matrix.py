"""Unit tests for the baseline harness: freeze manifest and model matrix (no server)."""

import json
import sys
from pathlib import Path

import pytest

REPO_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(REPO_SCRIPTS))

import freeze_eval  # noqa: E402
import run_model_matrix as rmm  # noqa: E402

GOLDEN_ITEM = """domain: demo
items:
  - id: demo_01
    template: demo_01
    question: "How many customers are there in total?"
    sql: "SELECT COUNT(*) AS n FROM customers"
    difficulty: easy
"""


def _make_root(root: Path) -> None:
    (root / "data/eval/golden").mkdir(parents=True)
    (root / "data/eval/golden/demo.yaml").write_text(GOLDEN_ITEM, encoding="utf-8")
    (root / "data/eval/unanswerable.yaml").write_text("items: []\n", encoding="utf-8")
    (root / "data/dictionaries").mkdir(parents=True)
    (root / "data/dictionaries/saas.yaml").write_text("tables: {}\n", encoding="utf-8")
    (root / "data/profiles").mkdir(parents=True)
    (root / "data/profiles/saas.yaml").write_text("id: saas\n", encoding="utf-8")
    for rel in freeze_eval.CODE_FILES:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(f"# {rel}\n", encoding="utf-8")
    (root / "src/t2sql/validation").mkdir(parents=True, exist_ok=True)
    (root / "src/t2sql/validation/splits.py").write_text("SALT = 10\n", encoding="utf-8")


def _manifest(files: dict[str, str], domains: dict | None = None, prompt: str = "v2") -> dict:
    return {
        "prompt_version": prompt,
        "files": files,
        "code_sha256": {"src/x.py": "c1"},
        "domains": domains or {"demo": {"dev": 1, "test": 0}},
    }


def test_diff_manifests_reports_each_kind_of_change():
    frozen = _manifest({"a.yaml": "1", "b.yaml": "2"})
    assert freeze_eval.diff_manifests(frozen, frozen) == []
    changed = _manifest({"a.yaml": "1", "b.yaml": "X", "c.yaml": "3"}, prompt="v3")
    problems = freeze_eval.diff_manifests(frozen, changed)
    assert any("prompt_version" in p for p in problems)
    assert "file changed: b.yaml" in problems
    assert "file added: c.yaml" in problems
    removed = _manifest({"a.yaml": "1"})
    assert "file removed: b.yaml" in freeze_eval.diff_manifests(frozen, removed)
    recount = _manifest({"a.yaml": "1", "b.yaml": "2"}, domains={"demo": {"dev": 2, "test": 0}})
    assert any("domain item counts" in p for p in freeze_eval.diff_manifests(frozen, recount))


def test_check_fails_when_manifest_missing(tmp_path):
    problems = freeze_eval.check(frozen_path=tmp_path / "FROZEN.json", root=tmp_path)
    assert problems and "missing" in problems[0]


def test_freeze_roundtrip_detects_golden_edit(tmp_path):
    _make_root(tmp_path)
    frozen = tmp_path / "eval" / "FROZEN.json"
    frozen.parent.mkdir()
    manifest = freeze_eval.build_manifest(tmp_path)
    frozen.write_text(json.dumps(manifest), encoding="utf-8")
    assert freeze_eval.check(frozen, tmp_path) == []
    assert manifest["totals"]["dev"] + manifest["totals"]["test"] == 1
    (tmp_path / "data/eval/golden/demo.yaml").write_text(
        GOLDEN_ITEM + "\n# edited\n", encoding="utf-8"
    )
    problems = freeze_eval.check(frozen, tmp_path)
    assert problems == ["file changed: data/eval/golden/demo.yaml"]


def test_resolve_models_adds_extra_and_honours_only(tmp_path):
    gguf = tmp_path / "tuned.gguf"
    gguf.write_bytes(b"x")
    models = rmm.resolve_models([f"tuned={gguf}"], only=["tuned"])
    assert [m.label for m in models] == ["tuned"]
    both = rmm.resolve_models([f"tuned={gguf}"], only=None)
    assert {m.label for m in both} >= {"qwen3-4b", "qwen2.5-coder-1.5b", "tuned"}
    with pytest.raises(SystemExit):
        rmm.resolve_models([], only=["nope"])
    with pytest.raises(SystemExit):
        rmm.resolve_models(["no-equals-sign"], only=None)


class FakeHooks(rmm.Hooks):
    """Records calls and writes the JSON that run_baseline.py would write."""

    def __init__(self, results_dir: Path, *, answers=False, fail_run=None):
        self.results_dir = results_dir
        self.events: list[str] = []
        self.answers = answers
        self.fail_run = fail_run

    def server_answers(self):
        return self.answers

    def start_server(self, model, label):
        self.events.append(f"start:{label}")
        return object()

    def wait_healthy(self, proc):
        self.events.append("healthy")

    def stop_server(self, proc):
        self.events.append("stop")

    def run_eval(self, argv):
        label = argv[argv.index("--label") + 1]
        split = argv[argv.index("--split") + 1]
        self.events.append(f"run:{label}")
        if self.fail_run and self.fail_run in label:
            return 1, None
        acc = 60.0 + (2.0 if label.endswith("dev2") else 0.0)
        summary = {
            "split": split,
            "n": 3,
            "execution_accuracy_pct": acc,
            "executes_pct": 80.0,
            "json_valid_pct": 90.0,
            "latency_s": {"p50": 3.0, "p95": 6.0},
        }
        (self.results_dir / f"{label}.json").write_text(
            json.dumps({"summary": summary, "items": []}), encoding="utf-8"
        )
        return 0, 1234

    def compare(self, a, b, split):
        return f"VERDICT: noise ({a.name} vs {b.name}, {split})"


@pytest.fixture
def frozen(tmp_path, monkeypatch):
    path = tmp_path / "FROZEN.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(freeze_eval, "FROZEN_PATH", path)
    monkeypatch.setattr(freeze_eval, "provenance", lambda root=None: _prov("abc123", "c1"))
    return path


def _prov(commit: str, code: str, dirty: list[str] | None = None) -> dict:
    return {
        "git_commit": commit,
        "dirty_code_files": dirty or [],
        "code_sha256": {"src/x.py": code},
    }


def test_run_model_starts_waits_runs_and_always_stops(tmp_path, frozen):
    hooks = FakeHooks(tmp_path)
    model = rmm.Model("m1", tmp_path / "m1.gguf")
    results = rmm.run_model(model, ["dev1", "dev2"], hooks, results_dir=tmp_path)
    assert hooks.events == [
        "start:m1",
        "healthy",
        "run:matrix_m1_dev1",
        "run:matrix_m1_dev2",
        "stop",
    ]
    assert results["dev2"].peak_mib == 1234
    data = json.loads((tmp_path / "matrix_m1_dev1.json").read_text(encoding="utf-8"))
    assert data["summary"]["matrix"]["model"] == "m1"
    assert data["summary"]["matrix"]["vram_peak_mib"] == 1234


def test_server_stopped_even_when_a_run_fails(tmp_path, frozen):
    hooks = FakeHooks(tmp_path, fail_run="dev2")
    model = rmm.Model("m1", tmp_path / "m1.gguf")
    with pytest.raises(RuntimeError, match="failed"):
        rmm.run_model(model, ["dev1", "dev2"], hooks, results_dir=tmp_path)
    assert hooks.events[-1] == "stop"


def test_main_refuses_when_freeze_check_fails(tmp_path, frozen, monkeypatch):
    monkeypatch.setattr(freeze_eval, "check", lambda: ["file changed: x.yaml"])
    hooks = FakeHooks(tmp_path)
    assert rmm.main([], hooks=hooks) == 2
    assert hooks.events == []


def test_main_refuses_when_port_already_answers(tmp_path, frozen, monkeypatch):
    monkeypatch.setattr(freeze_eval, "check", lambda: [])
    hooks = FakeHooks(tmp_path, answers=True)
    assert rmm.main([], hooks=hooks) == 3
    assert hooks.events == []


def test_comparison_plan_covers_noise_floor_and_model_pairs():
    a, b = rmm.Model("a", Path("a.gguf")), rmm.Model("b", Path("b.gguf"))
    plan = rmm.comparison_plan([a, b], ["dev1", "dev2", "test"])
    assert ("matrix_a_dev1", "matrix_a_dev2", "dev") in plan
    assert ("matrix_b_dev1", "matrix_b_dev2", "dev") in plan
    assert ("matrix_a_test", "matrix_b_test", "test") in plan
    assert len(plan) == 2 + 3
    assert rmm.comparison_plan([a], ["dev1", "dev2"]) == [("matrix_a_dev1", "matrix_a_dev2", "dev")]


def test_build_summary_table_has_noise_delta_and_comparisons(tmp_path, frozen):
    hooks = FakeHooks(tmp_path)
    model = rmm.Model("m1", tmp_path / "m1.gguf")
    results = rmm.run_model(model, ["dev1", "dev2"], hooks, results_dir=tmp_path)
    plan = rmm.comparison_plan([model], ["dev1", "dev2"])
    text = rmm.build_summary([model], {"m1": results}, plan, hooks, results_dir=tmp_path)
    assert "| m1 | dev2 | dev | 3 | 62.0 | 80.0 | 10.0 | 3.0 | 6.0 | 1234 | +2.0 |" in text
    assert "VERDICT: noise" in text
    assert "### matrix_m1_dev1 vs matrix_m1_dev2" in text


def test_manifest_hashes_code_and_diff_flags_code_change():
    frozen_m = _manifest({"a.yaml": "1"})
    changed = dict(frozen_m, code_sha256={"src/x.py": "c2"})
    assert freeze_eval.diff_manifests(frozen_m, changed) == ["code changed: src/x.py"]
    no_key = {k: v for k, v in frozen_m.items() if k != "code_sha256"}
    assert any("no code_sha256" in p for p in freeze_eval.diff_manifests(no_key, frozen_m))


def test_manifest_contains_every_code_file(tmp_path):
    _make_root(tmp_path)
    manifest = freeze_eval.build_manifest(tmp_path)
    assert set(manifest["code_sha256"]) == set(freeze_eval.CODE_FILES)


def test_code_mismatch_detects_differences_and_missing_provenance():
    a, b = _prov("c", "h1"), _prov("c", "h1")
    assert freeze_eval.code_mismatch(a, b) == []
    issues = freeze_eval.code_mismatch(a, _prov("c", "h2"), "base", "tuned")
    assert len(issues) == 1 and "src/x.py" in issues[0] and "base" in issues[0]
    assert "no code provenance" in freeze_eval.code_mismatch(a, None)[0]
    assert "no code provenance" in freeze_eval.code_mismatch({"git_commit": "x"}, b)[0]


def test_code_warnings_reads_result_files(tmp_path):
    for name, code in (("matrix_a_dev1", "h1"), ("matrix_a_dev2", "h2")):
        summary = {"matrix": {"code": _prov("c", code)}}
        (tmp_path / f"{name}.json").write_text(json.dumps({"summary": summary}), encoding="utf-8")
    warnings = rmm.code_warnings([("matrix_a_dev1", "matrix_a_dev2", "dev")], tmp_path)
    assert warnings and "matrix_a_dev1 vs matrix_a_dev2" in warnings[0]


def test_strict_refuses_when_code_changes_between_runs(tmp_path, frozen, monkeypatch):
    calls = iter([_prov("c", "h1"), _prov("c", "h2")])
    monkeypatch.setattr(freeze_eval, "provenance", lambda root=None: next(calls))
    monkeypatch.setattr(freeze_eval, "check", lambda: [])
    monkeypatch.setattr(rmm, "RESULTS_DIR", tmp_path)
    hooks = FakeHooks(tmp_path)
    assert rmm.main(["--only", "qwen3-4b", "--strict"], hooks=hooks) == 4


def test_non_strict_warns_but_succeeds_on_code_change(tmp_path, frozen, monkeypatch, capsys):
    calls = iter([_prov("c", "h1"), _prov("c", "h2")])
    monkeypatch.setattr(freeze_eval, "provenance", lambda root=None: next(calls))
    monkeypatch.setattr(freeze_eval, "check", lambda: [])
    monkeypatch.setattr(rmm, "RESULTS_DIR", tmp_path)
    hooks = FakeHooks(tmp_path)
    assert rmm.main(["--only", "qwen3-4b"], hooks=hooks) == 0
    assert "DIFFERENT CODE" in capsys.readouterr().err
