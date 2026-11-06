"""Zip what a Colab/Kaggle training run needs into dist/colab_bundle.zip (plus a checksum file).

Contents:
  data/training/{train,val,train_25,train_50}.jsonl   (missing files: reported, bundle still built
                                                       with the rest unless --strict)
  manifest.json                                        (file list, sizes, SHA-256, git commit)
  src/t2sql/generation/prompt.py                       (the one prompt builder, for reference)
  training/masking.py, training/sweep.yaml             (what the notebook imports or reads)
  requirements-train.txt                               (pins for the notebook; verify)

Usage (repo root):  python scripts/make_colab_bundle.py [--out dist] [--strict]
Writes dist/colab_bundle.zip and dist/colab_bundle.zip.sha256. Never includes .env or secrets.
UNTESTED on Colab; unit tests use temp dirs (tests/unit/test_colab_bundle.py).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DATA_FILES = ["train.jsonl", "val.jsonl", "train_25.jsonl", "train_50.jsonl"]
EXTRA_FILES = [
    "src/t2sql/generation/prompt.py",
    "training/masking.py",
    "training/storage.py",
    "training/sweep.yaml",
]
# Pins: verify before use (PyPI/web check done 2026-11-07 for peft/transformers/trl/accelerate
# only; bitsandbytes not verified). Not installed by this script.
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


def collect(repo: Path) -> tuple[list[tuple[Path, str]], list[str]]:
    """Return (files to zip as (source, arcname), missing data files)."""
    items: list[tuple[Path, str]] = []
    missing: list[str] = []
    for name in DATA_FILES:
        src = repo / "data" / "training" / name
        if src.is_file():
            items.append((src, f"data/training/{name}"))
        else:
            missing.append(f"data/training/{name}")
    for rel in EXTRA_FILES:
        src = repo / rel
        if src.is_file():
            items.append((src, rel))
        else:
            missing.append(rel)
    return items, missing


def build(repo: Path, out_dir: Path, strict: bool = False) -> Path:
    items, missing = collect(repo)
    if missing:
        print("MISSING (not in bundle):")
        for m in missing:
            print("  -", m)
        if strict:
            raise SystemExit("--strict: refusing to build an incomplete bundle")
        if not any(a.startswith("data/training/") for _, a in items):
            raise SystemExit(
                "no training data found: the data worker must produce "
                "data/training/*.jsonl first (python -m training.data_gen.build_dataset)"
            )
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / "colab_bundle.zip"
    requirements_text = REQUIREMENTS
    manifest = {
        "git_commit": git_commit(repo),
        "missing": missing,
        "files": [],
    }
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for src, arc in items:
            zf.write(src, arc)
            manifest["files"].append(
                {"path": arc, "bytes": src.stat().st_size, "sha256": sha256(src)}
            )
        zf.writestr("requirements-train.txt", requirements_text)
        manifest["files"].append(
            {
                "path": "requirements-train.txt",
                "bytes": len(requirements_text.encode("utf-8")),
                "sha256": hashlib.sha256(requirements_text.encode("utf-8")).hexdigest(),
            }
        )
        zf.writestr("manifest.json", json.dumps(manifest, indent=2))
    digest = sha256(zip_path)
    (out_dir / "colab_bundle.zip.sha256").write_text(
        f"{digest}  colab_bundle.zip\n", encoding="utf-8"
    )
    print(f"wrote {zip_path} ({zip_path.stat().st_size} bytes) sha256={digest}")
    return zip_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=str(REPO / "dist"))
    parser.add_argument("--strict", action="store_true", help="fail if any file is missing")
    args = parser.parse_args(argv)
    build(REPO, Path(args.out), strict=args.strict)
    return 0


if __name__ == "__main__":
    sys.exit(main())
