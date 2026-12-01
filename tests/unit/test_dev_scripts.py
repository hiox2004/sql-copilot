"""The dev launcher scripts (scripts/dev_up.sh, scripts/dev_down.sh).

Only syntax and the --dry-run plan are tested. Nothing is started or stopped: a real run needs
Docker, the model and the GPU, and must not touch a stack another agent is using.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
UP = ROOT / "scripts" / "dev_up.sh"
DOWN = ROOT / "scripts" / "dev_down.sh"
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(BASH is None, reason="needs bash (Git Bash on Windows)")


def _bash(
    script: str, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    full_env = os.environ.copy()
    full_env.pop("MODEL", None)
    if env:
        full_env.update(env)
    return subprocess.run(
        [BASH, script, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        env=full_env,
    )


def test_both_scripts_have_valid_syntax():
    for path in (UP, DOWN):
        result = subprocess.run([BASH, "-n", str(path)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


def test_up_dry_run_prints_plan_in_order():
    result = _bash("scripts/dev_up.sh", "--dry-run")
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "docker compose -f infra/docker-compose.yml --env-file .env up -d" in out
    assert "scripts/start_llama.sh" in out
    assert "http://127.0.0.1:8080/health" in out
    assert "uvicorn api.main:app --host 127.0.0.1 --port 8000" in out
    assert "http://127.0.0.1:8000/health" in out
    assert "streamlit run app/streamlit_app.py" in out
    assert "--server.port 8501" in out
    assert "http://127.0.0.1:8501/_stcore/health" in out
    steps = [out.index(s) for s in ("step 1/4", "step 2/4", "step 3/4", "step 4/4")]
    assert steps == sorted(steps)
    assert "localhost" not in out


def test_up_dry_run_uses_default_and_overridden_model():
    default = _bash("scripts/dev_up.sh", "--dry-run").stdout
    assert "models/qwen3-4b-instruct-2507/Qwen3-4B-Instruct-2507-Q4_K_M.gguf" in default
    custom = _bash(
        "scripts/dev_up.sh", "--dry-run", env={"MODEL": "models/other/custom.gguf"}
    ).stdout
    assert "MODEL=models/other/custom.gguf bash scripts/start_llama.sh" in custom


def test_no_ui_drops_streamlit_only():
    out = _bash("scripts/dev_up.sh", "--dry-run", "--no-ui").stdout
    assert "streamlit" not in out
    assert "UI skipped" in out
    assert "uvicorn api.main:app" in out


def test_dry_run_creates_no_run_folder():
    run_dir = ROOT / ".run"
    existed = run_dir.exists()
    _bash("scripts/dev_up.sh", "--dry-run")
    _bash("scripts/dev_down.sh", "--dry-run")
    assert run_dir.exists() == existed


def test_down_dry_run_never_removes_volumes():
    result = _bash("scripts/dev_down.sh", "--dry-run")
    assert result.returncode == 0, result.stderr
    compose_lines = [line for line in result.stdout.splitlines() if "docker compose" in line]
    assert len(compose_lines) == 1
    tokens = compose_lines[0].split()
    assert "down" in tokens
    assert "-v" not in tokens and "--volumes" not in tokens
    assert "localhost" not in result.stdout


def test_unknown_option_is_rejected():
    assert _bash("scripts/dev_up.sh", "--bogus").returncode == 2
    assert _bash("scripts/dev_down.sh", "--bogus").returncode == 2


def test_scripts_never_use_localhost_or_compose_volume_wipe():
    for path in (UP, DOWN):
        text = path.read_text(encoding="utf-8")
        assert "localhost" not in text, path.name
        assert " -v " not in text and "--volumes" not in text, path.name


def test_run_folder_is_gitignored():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".run/" in lines
