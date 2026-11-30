import hashlib
import json
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import make_colab_bundle as mcb  # noqa: E402


def make_code(root: Path) -> None:
    for rel in mcb.CODE_FILES:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# {rel}\n", encoding="utf-8")


def make_repo(root: Path, data: bool = True) -> Path:
    if data:
        (root / "data" / "training").mkdir(parents=True)
        for name in ("train.jsonl", "val.jsonl"):
            (root / "data" / "training" / name).write_text('{"messages": []}\n', encoding="utf-8")
    make_code(root)
    return root


def make_arm(root: Path, arm: str, skip: tuple[str, ...] = ()) -> None:
    arm_dir = root / "data" / "training" / "arms" / arm
    arm_dir.mkdir(parents=True)
    for name in mcb.ARM_FILES:
        if name not in skip:
            (arm_dir / name).write_text('{"messages": []}\n', encoding="utf-8")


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
    assert manifest["missing"] == [
        "data/training/val_devlike.jsonl",
        "data/training/train_25.jsonl",
        "data/training/train_50.jsonl",
    ]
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


def test_arm_bundle_packs_five_files_and_manifest(tmp_path):
    repo = make_repo(tmp_path / "repo")
    make_arm(repo, "A1")
    zip_path = mcb.build_arm(repo, tmp_path / "dist", "A1")
    assert zip_path.name == "colab_bundle_A1.zip"
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        for f in mcb.ARM_FILES:
            assert f"data/training/{f}" in names
        assert "training/qlora_colab.py" in names
        assert "src/t2sql/generation/prompt.py" in names
        bundle = json.loads(zf.read("manifest.json"))
    assert bundle["arm"] == "A1" and bundle["missing"] == []
    checksum = (tmp_path / "dist" / "colab_bundle_A1.zip.sha256").read_text(encoding="utf-8")
    assert checksum.split()[0] == hashlib.sha256(zip_path.read_bytes()).hexdigest()


def test_arm_missing_file_names_the_arm(tmp_path):
    repo = make_repo(tmp_path / "repo")
    make_arm(repo, "A2", skip=("val_paraphrase.jsonl",))
    with pytest.raises(SystemExit) as err:
        mcb.build_arm(repo, tmp_path / "dist", "A2")
    assert "arm A2" in str(err.value) and "val_paraphrase.jsonl" in str(err.value)


def test_arm_without_directory_fails_clearly(tmp_path):
    repo = make_repo(tmp_path / "repo")
    with pytest.raises(SystemExit, match="arm A3"):
        mcb.build_arm(repo, tmp_path / "dist", "A3")


def test_bad_arm_name_rejected(tmp_path):
    repo = make_repo(tmp_path / "repo")
    with pytest.raises(SystemExit, match="invalid arm"):
        mcb.build_arm(repo, tmp_path / "dist", "../x")


def test_secrets_are_not_bundled(tmp_path):
    repo = make_repo(tmp_path / "repo")
    make_arm(repo, "A1")
    (repo / ".env").write_text("HF_TOKEN=hf_secret\n", encoding="utf-8")
    zip_path = mcb.build_arm(repo, tmp_path / "dist", "A1")
    with zipfile.ZipFile(zip_path) as zf:
        assert all(".env" not in n for n in zf.namelist())
        assert b"hf_secret" not in b"".join(zf.read(n) for n in zf.namelist())
