"""Freeze the evaluation inputs so every baseline and post-fine-tune run uses the same eval.

Usage:
    python scripts/freeze_eval.py           # write eval/FROZEN.json (overwrites it)
    python scripts/freeze_eval.py --check   # exit 1 if anything differs from eval/FROZEN.json

Frozen: SHA-256 of every golden file, the unanswerable set, the split rule, the dictionary and
profile, the prompt version, the code that shapes a run (CODE_FILES, under "code_sha256"), and the
dev/test item count per golden domain. Any golden or code edit after freezing makes --check fail;
re-freeze deliberately and record why in docs/results/.

Rule: base and tuned runs must come from identical code hashes (see docs/results/017).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from t2sql.generation.prompt import PROMPT_VERSION
from t2sql.validation.golden import load_golden_file
from t2sql.validation.splits import split_of

REPO_ROOT = Path(__file__).resolve().parents[1]
FROZEN_PATH = REPO_ROOT / "eval" / "FROZEN.json"
DICTIONARY = "data/dictionaries/saas.yaml"
PROFILE = "data/profiles/saas.yaml"
SPLIT_RULE = "src/t2sql/validation/splits.py"
UNANSWERABLE = "data/eval/unanswerable.yaml"
# Code that shapes what a run measures: prompt, context, retrieval, scoring, the runner itself.
CODE_FILES = [
    "src/t2sql/generation/prompt.py",
    "src/t2sql/retrieval/context.py",
    "src/t2sql/retrieval/retrieve.py",
    "src/t2sql/retrieval/bm25.py",
    "src/t2sql/core/result_compare.py",
    "src/t2sql/validation/splits.py",
    "scripts/run_baseline.py",
    # Added 2026-11-30 (entry 033): the best config runs through these, so they shape a run too.
    "scripts/run_rag_eval.py",
    "src/t2sql/retrieval/examples_v2.py",
    # Added 2026-12-01 (entry 050): held-out runs go through these (one spend per set, ledger).
    "scripts/run_consistency_eval.py",
    "src/t2sql/core/test_ledger.py",
    "src/t2sql/retrieval/examples.py",
]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def golden_paths(root: Path) -> list[Path]:
    return sorted((root / "data" / "eval" / "golden").glob("*.yaml"))


# Held-out sets (added 2026-11-30, roadmap Phase 1): never tuned on, no dev/test split, spent once.
HELDOUT_DIRS = {"hard": "data/eval/hard", "northwind": "data/eval/northwind"}
HELDOUT_EXTRA = ["data/dictionaries/northwind.yaml", "data/profiles/northwind.yaml"]


def heldout_paths(root: Path) -> dict[str, list[Path]]:
    return {name: sorted((root / rel).glob("*.yaml")) for name, rel in HELDOUT_DIRS.items()}


def code_hashes(root: Path | None = None) -> dict[str, str]:
    root = root or REPO_ROOT
    return {rel: sha256(root / rel) for rel in CODE_FILES}


def provenance(root: Path | None = None) -> dict:
    """What produced a run: git commit, uncommitted edits to CODE_FILES, and their hashes."""
    root = root or REPO_ROOT

    def git(*args: str) -> str:
        out = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
        return out.stdout.strip() if out.returncode == 0 else ""

    commit = git("rev-parse", "HEAD") or "unknown"
    dirty = [
        line[3:].replace("\\", "/")
        for line in git("status", "--porcelain", "--", *CODE_FILES).splitlines()
        if line.strip()
    ]
    return {"git_commit": commit, "dirty_code_files": dirty, "code_sha256": code_hashes(root)}


def code_mismatch(a: dict | None, b: dict | None, label_a: str = "A", label_b: str = "B") -> list:
    """Warnings when two runs were produced by different code. Empty list = identical code."""
    if not a or "code_sha256" not in a or not b or "code_sha256" not in b:
        return [f"no code provenance recorded for {label_a} or {label_b}: re-run the baseline"]
    old, new = a["code_sha256"], b["code_sha256"]
    out = []
    for path in sorted(set(old) | set(new)):
        if old.get(path) != new.get(path):
            out.append(
                f"code differs in {path}: {label_a} {old.get(path, '-')[:12]} vs "
                f"{label_b} {new.get(path, '-')[:12]}"
            )
    return out


def build_manifest(root: Path | None = None) -> dict:
    """Hash every frozen input and count dev/test items per golden domain."""
    root = root or REPO_ROOT
    rel_paths = [p.relative_to(root).as_posix() for p in golden_paths(root)]
    rel_paths += [UNANSWERABLE, SPLIT_RULE, DICTIONARY, PROFILE]
    heldout = heldout_paths(root)
    for paths in heldout.values():
        rel_paths += [p.relative_to(root).as_posix() for p in paths]
    rel_paths += [rel for rel in HELDOUT_EXTRA if (root / rel).exists()]
    files = {rel: sha256(root / rel) for rel in rel_paths}
    heldout_counts = {
        name: sum(len(load_golden_file(p).items) for p in paths) for name, paths in heldout.items()
    }
    domains: dict[str, dict[str, int]] = {}
    for path in golden_paths(root):
        gf = load_golden_file(path)
        counts = {"dev": 0, "test": 0}
        for item in gf.items:
            counts[split_of(item.template)] += 1
        domains[gf.domain] = counts
    totals = {split: sum(c[split] for c in domains.values()) for split in ("dev", "test")}
    return {
        "frozen_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "prompt_version": PROMPT_VERSION,
        "files": files,
        "code_sha256": code_hashes(root),
        "domains": dict(sorted(domains.items())),
        "totals": totals,
        "heldout": heldout_counts,
    }


def diff_manifests(frozen: dict, current: dict) -> list[str]:
    """Human-readable list of differences; empty means the eval is unchanged."""
    problems: list[str] = []
    if frozen.get("prompt_version") != current["prompt_version"]:
        problems.append(
            f"prompt_version: frozen {frozen.get('prompt_version')!r} "
            f"-> now {current['prompt_version']!r}"
        )
    old_files, new_files = frozen.get("files", {}), current["files"]
    for path in sorted(set(old_files) | set(new_files)):
        if path not in new_files:
            problems.append(f"file removed: {path}")
        elif path not in old_files:
            problems.append(f"file added: {path}")
        elif old_files[path] != new_files[path]:
            problems.append(f"file changed: {path}")
    if "code_sha256" not in frozen:
        problems.append("frozen manifest has no code_sha256: re-freeze with this version")
    else:
        old_code, new_code = frozen["code_sha256"], current["code_sha256"]
        for path in sorted(set(old_code) | set(new_code)):
            if old_code.get(path) != new_code.get(path):
                problems.append(f"code changed: {path}")
    if frozen.get("domains") != current["domains"]:
        problems.append(
            f"domain item counts changed: frozen {frozen.get('domains')} "
            f"-> now {current['domains']}"
        )
    return problems


def check(frozen_path: Path | None = None, root: Path | None = None) -> list[str]:
    """Problems with the current eval inputs versus the frozen manifest (empty = OK)."""
    frozen_path = frozen_path or FROZEN_PATH
    root = root or REPO_ROOT
    if not frozen_path.exists():
        return [f"{frozen_path} missing: run python scripts/freeze_eval.py first"]
    frozen = json.loads(frozen_path.read_text(encoding="utf-8"))
    return diff_manifests(frozen, build_manifest(root))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="verify, do not write")
    args = parser.parse_args(argv)
    if args.check:
        problems = check()
        if problems:
            print("EVAL NOT FROZEN-CLEAN:")
            for line in problems:
                print(f"  - {line}")
            return 1
        print(f"OK: eval matches {FROZEN_PATH.relative_to(REPO_ROOT).as_posix()}")
        return 0
    manifest = build_manifest()
    FROZEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    FROZEN_PATH.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {FROZEN_PATH} ({len(manifest['files'])} files, totals {manifest['totals']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
