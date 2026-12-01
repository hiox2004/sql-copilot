"""Offline: report the Phase 3 test-split result for all 78 items and for the 61 never-seen items.

Entry 032 scored 17 test ids once (2026-11-06, old prompt). Those ids come ONLY from that
pre-existing file, never from a Phase 3 result. The never-seen figure is the same single Phase 3
run filtered to the ids not in that file. No model, no database.

Usage:
  .venv/Scripts/python scripts/audit/test_never_seen.py
  .venv/Scripts/python scripts/audit/test_never_seen.py --run eval/results/consistency_p3_test.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import eval_selective as es  # noqa: E402  (sibling module, offline helpers only)

REPO = Path(__file__).resolve().parents[2]
DEFAULT_RUN = REPO / "eval" / "results" / "consistency_p3_test.json"
SEEN_FILE = REPO / "eval" / "results" / "q3_4b_test_norepair.json"  # entry 032, pre-existing
FROZEN_CUT = es.FROZEN_R3_CUT


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def seen_ids(path: Path = SEEN_FILE) -> set[str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data["items"] if isinstance(data, dict) else data
    return {str(it["id"]) for it in items}


def block(label: str, items: Sequence[dict[str, Any]]) -> list[str]:
    n = len(items)
    k = sum(1 for it in items if it["greedy_correct"])
    lo, hi = wilson(k, n)
    m = es.frozen_r3_metrics(items, FROZEN_CUT)
    sel = "n/a" if m["selective_accuracy"] is None else f"{100 * m['selective_accuracy']:.1f}%"
    wlo = "n/a" if m["wilson_low"] is None else f"{100 * m['wilson_low']:.1f}%"
    verdict = (
        "PASS"
        if m["confident_wrong_rate"] <= 0.05 + 1e-9 and m["coverage"] >= 0.60 - 1e-9
        else "FAIL"
    )
    return [
        f"{label} (n={n})",
        f"  greedy exec accuracy {100 * k / n:.1f}% ({k}/{n}), "
        f"Wilson 95% [{100 * lo:.1f}, {100 * hi:.1f}]",
        f"  frozen R3 (cut {FROZEN_CUT}): "
        f"coverage {100 * m['coverage']:.1f}% ({m['n_confident']}), "
        f"conf-wrong/all {100 * m['confident_wrong_rate']:.1f}%, selective acc {sel}, "
        f"Wilson low {wlo}, target {verdict}",
    ]


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--run", type=Path, default=DEFAULT_RUN)
    args = p.parse_args(argv)
    data = json.loads(args.run.read_text(encoding="utf-8"))
    items = data["items"]
    seen = seen_ids()
    never = [it for it in items if str(it["id"]) not in seen]
    seen_in_run = [it for it in items if str(it["id"]) in seen]
    print(f"Seen-once ids (entry 032 file): {len(seen)}; present in run: {len(seen_in_run)}")
    for line in block("All test items", items):
        print(line)
    for line in block("Never-seen test items", never):
        print(line)
    if len(items) - len(never) != len(seen_in_run):
        print("WARNING: seen-id count mismatch")
    return 0


if __name__ == "__main__":
    sys.exit(main())
