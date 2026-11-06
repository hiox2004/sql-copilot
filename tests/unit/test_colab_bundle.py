import hashlib
import json
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import make_colab_bundle as mcb  # noqa: E402


def make_repo(root: Path, data: bool = True, extras: bool = True) -> Path:
    if data:
        (root / "data" / "training").mkdir(parents=True)
        for name in ("train.jsonl", "val.jsonl"):
            (root / "data" / "training" / name).write_text('{"messages": []}\n', encoding="utf-8")
    if extras:
        for rel in mcb.EXTRA_FILES:
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"# {rel}\n", encoding="utf-8")
    return root


def test_bundle_has_data_manifest_requirements_and_checksum(tmp_path):
    repo = make_repo(tmp_path / "repo")
    out = tmp_path / "dist"
    zip_path = mcb.build(repo, out)
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert "data/training/train.jsonl" in names
        assert "data/training/val.jsonl" in names
        assert "src/t2sql/generation/prompt.py" in names
        assert "requirements-train.txt" in names
        manifest = json.loads(zf.read("manifest.json"))
    assert manifest["missing"] == ["data/training/train_25.jsonl", "data/training/train_50.jsonl"]
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    checksum = (out / "colab_bundle.zip.sha256").read_text(encoding="utf-8")
    assert checksum.split()[0] == digest


def test_missing_data_is_clear_error(tmp_path):
    repo = make_repo(tmp_path / "repo", data=False)
    with pytest.raises(SystemExit, match="data worker"):
        mcb.build(repo, tmp_path / "dist")


def test_strict_fails_on_any_missing(tmp_path):
    repo = make_repo(tmp_path / "repo")
    with pytest.raises(SystemExit, match="strict"):
        mcb.build(repo, tmp_path / "dist", strict=True)


def test_secrets_are_not_bundled(tmp_path):
    repo = make_repo(tmp_path / "repo")
    (repo / ".env").write_text("HF_TOKEN=hf_secret\n", encoding="utf-8")
    zip_path = mcb.build(repo, tmp_path / "dist")
    with zipfile.ZipFile(zip_path) as zf:
        assert all(".env" not in n for n in zf.namelist())
        assert b"hf_secret" not in b"".join(zf.read(n) for n in zf.namelist())
