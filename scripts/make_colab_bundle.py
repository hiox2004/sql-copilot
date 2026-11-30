"""Zip what a Colab/Kaggle training run needs into a bundle, plus a SHA-256 checksum file.

Default (no --arm): dist/colab_bundle.zip with data/training/{train,val,train_25,train_50}.jsonl.
Arm (--arm A1): dist/colab_bundle_A1.zip with data/training/arms/A1/{train,val,val_devlike,
val_paraphrase,train_25,train_50}.jsonl + manifest.json, unpacked under data/training/ inside the
zip. The arm's files are required: a missing file is an error that names the arm.
The bundle manifest records the SHA-256 of train, val and val_devlike (data_sha256), so a run can
show which data it trained on (qlora_colab.py puts the first 8 hex of train into RUN_ID).

Both bundles also hold: the prompt builder source, training/{qlora_colab.py (the notebook),
masking.py, storage.py, sweep.yaml}, requirements-train.txt (pins), and a bundle manifest.json.

Usage (repo root):
  python scripts/make_colab_bundle.py [--out dist] [--strict]
  python scripts/make_colab_bundle.py --arm A1 [--out dist]
Upload the zip to Drive, unzip it, then set DATA_DIR in the notebook (data/training is gitignored,
so a git clone of the repo has no data). Never includes .env or secrets.
UNTESTED on Colab; unit tests use temp dirs (tests/unit/test_colab_bundle.py).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DATA_FILES = ["train.jsonl", "val.jsonl", "val_devlike.jsonl", "train_25.jsonl", "train_50.jsonl"]
ARM_FILES = [
    "train.jsonl",
    "val.jsonl",
    "val_devlike.jsonl",  # dev golden in training format (training/data_gen/devlike_val.py)
    "val_paraphrase.jsonl",
    "train_25.jsonl",
    "train_50.jsonl",
    "manifest.json",
]
CODE_FILES = [
    "src/t2sql/generation/prompt.py",
    "training/qlora_colab.py",
    "training/masking.py",
    "training/storage.py",
    "training/merge_adapter.py",
    "training/sweep.yaml",
]
# Pins: verify before use. Checked by web search 2026-11-07 for peft, transformers, accelerate
# (and trl, which is not used). bitsandbytes NOT verified.
REQUIREMENTS = """\
# Colab/Kaggle training pins. UNTESTED on GPU. Verify each before a real run.
transformers>=5.0          # verified via web search (PEFT guide: transformers v5 line)
peft>=0.19.1               # verified via web search (release listing, 2026-04)
accelerate>=1.4.0          # minimum from trl metadata; verify
bitsandbytes>=0.45         # NOT verified; verify current stable on PyPI
datasets
pyyaml
huggingface_hub            # only for the optional HF checkpoint backend
"""
HASHED_DATA = ["train.jsonl", "val.jsonl", "val_devlike.jsonl"]
ARM_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git_commit(repo: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def collect_default(repo: Path) -> tuple[list[tuple[Path, str]], list[str]]:
    """Default bundle: (files as (source, arcname), missing data files)."""
    items: list[tuple[Path, str]] = []
    missing: list[str] = []
    for name in DATA_FILES:
        src = repo / "data" / "training" / name
        if src.is_file():
            items.append((src, f"data/training/{name}"))
        else:
            missing.append(f"data/training/{name}")
    for rel in CODE_FILES:
        src = repo / rel
        if src.is_file():
            items.append((src, rel))
        else:
            missing.append(rel)
    return items, missing


def collect_arm(repo: Path, arm: str) -> list[tuple[Path, str]]:
    """Arm bundle: every arm file is required; SystemExit names the arm if one is missing."""
    arm_dir = repo / "data" / "training" / "arms" / arm
    missing = [f for f in ARM_FILES if not (arm_dir / f).is_file()]
    if missing:
        raise SystemExit(
            f"arm {arm}: missing {', '.join(missing)} in {arm_dir}. The data worker must produce "
            f"data/training/arms/{arm}/ (see the arm contract) before bundling."
        )
    items = [(arm_dir / f, f"data/training/{f}") for f in ARM_FILES]
    for rel in CODE_FILES:
        src = repo / rel
        if not src.is_file():
            raise SystemExit(f"arm {arm}: code file missing: {rel}")
        items.append((src, rel))
    return items


def write_bundle(zip_path: Path, items: list[tuple[Path, str]], meta: dict) -> Path:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    manifest = {**meta, "files": []}
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for src, arc in items:
            zf.write(src, arc)
            manifest["files"].append(
                {"path": arc, "bytes": src.stat().st_size, "sha256": sha256(src)}
            )
        data = REQUIREMENTS.encode("utf-8")
        zf.writestr("requirements-train.txt", data)
        manifest["files"].append(
            {
                "path": "requirements-train.txt",
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
        zf.writestr("manifest.json", json.dumps(manifest, indent=2))
    digest = sha256(zip_path)
    (zip_path.parent / (zip_path.name + ".sha256")).write_text(
        f"{digest}  {zip_path.name}\n", encoding="utf-8"
    )
    print(f"wrote {zip_path} ({zip_path.stat().st_size} bytes) sha256={digest}")
    return zip_path


def build(repo: Path, out_dir: Path, strict: bool = False) -> Path:
    items, missing = collect_default(repo)
    if missing:
        print("MISSING (not in bundle):")
        for m in missing:
            print("  -", m)
        if strict:
            raise SystemExit("--strict: refusing to build an incomplete bundle")
        if not any(a.startswith("data/training/") for _, a in items):
            raise SystemExit(
                "no training data found: the data worker must produce data/training/*.jsonl "
                "first (python -m training.data_gen.build_dataset)"
            )
    meta = {"git_commit": git_commit(repo), "missing": missing}
    return write_bundle(out_dir / "colab_bundle.zip", items, meta)


def build_arm(repo: Path, out_dir: Path, arm: str) -> Path:
    if not ARM_RE.match(arm):
        raise SystemExit(f"invalid arm name {arm!r}: use letters, digits, - or _")
    items = collect_arm(repo, arm)
    arm_dir = repo / "data" / "training" / "arms" / arm
    data_sha = {name: sha256(arm_dir / name) for name in HASHED_DATA}
    meta = {"git_commit": git_commit(repo), "arm": arm, "missing": [], "data_sha256": data_sha}
    return write_bundle(out_dir / f"colab_bundle_{arm}.zip", items, meta)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=str(REPO / "dist"))
    parser.add_argument("--strict", action="store_true", help="fail if any file is missing")
    parser.add_argument("--arm", help="bundle one arm, e.g. A1 (data/training/arms/A1/)")
    args = parser.parse_args(argv)
    if args.arm:
        build_arm(REPO, Path(args.out), args.arm)
    else:
        build(REPO, Path(args.out), strict=args.strict)
    return 0


if __name__ == "__main__":
    sys.exit(main())
