"""Freeze the evaluation inputs so every baseline and post-fine-tune run uses the same eval.

Usage:
    python scripts/freeze_eval.py           # write eval/FROZEN.json (overwrites it)
    python scripts/freeze_eval.py --check   # exit 1 if anything differs from eval/FROZEN.json

Frozen: SHA-256 of every golden file, the unanswerable set, the split rule, the dictionary and
profile, the prompt version, and the dev/test item count per golden domain. Any golden edit after
freezing makes --check fail; re-freeze deliberately and record why in docs/results/.
"""

from __future__ import annotations

import argparse
import hashlib
import json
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


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def golden_paths(root: Path) -> list[Path]:
    return sorted((root / "data" / "eval" / "golden").glob("*.yaml"))


def build_manifest(root: Path | None = None) -> dict:
    """Hash every frozen input and count dev/test items per golden domain."""
    root = root or REPO_ROOT
    rel_paths = [p.relative_to(root).as_posix() for p in golden_paths(root)]
    rel_paths += [UNANSWERABLE, SPLIT_RULE, DICTIONARY, PROFILE]
    files = {rel: sha256(root / rel) for rel in rel_paths}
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
        "domains": dict(sorted(domains.items())),
        "totals": totals,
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
