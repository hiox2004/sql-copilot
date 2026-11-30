"""Preflight for a training arm: every numeric gate from docs/audit/08-training-plan.md section 6.

Usage (repo root, DB not needed):
  python scripts/audit/preflight.py data/training/arms/B1
Prints PASS / FAIL per gate and the MANUAL items, exits 1 on any FAIL.

Everything is recomputed from the arm files (train/val/val_paraphrase/val_devlike .jsonl and
manifest.json); the manifest is only checked for presence and file hashes. Shape rules reuse
training.data_gen.build_dataset (the same functions the assembler used). Definition rules are
imported from BOTH training/data_gen/gates.py and scripts/audit/definition_audit.py. The twin rule
is the difflib rule (B1_TWIN_RATIO) over ALL golden items, dev and test.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from training.data_gen.build_dataset import (  # noqa: E402
    B1_IDIOM_SHARE,
    B1_MAX_PER_SQL,
    B1_MAX_SKELETON_SHARE,
    B1_MIN_SKELETONS,
    B1_SINGLE_TEMPLATE_CAP,
    B1_TARGET_ROWS,
    B1_TWIN_RATIO,
    b1_skeleton,
    golden_twin,
    is_idiom,
    norm_sql,
    profile_sqlglot_name,
    shape_bucket,
)

from t2sql.validation.splits import split_of  # noqa: E402

B1_MIN_ROWS = 1800  # size gate: the arm must reach about B1_TARGET_ROWS (2000)
JOIN_RANGE = (0.33, 0.37)  # any join
JOIN2_RANGE = (0.08, 0.12)  # 2+ joins
SINGLE_MAX = 0.55  # single table, no join
FILES = ("train", "val", "val_paraphrase")
MANUAL = (
    "paraphrase re-audit: two fresh independent 100-row readings, >= 95% ok (docs/audit/02*)",
    "Colab smoke run of the bundle (docs/results/022-finetune-runbook.md)",
    "leak audit clean: python scripts/audit/leak_audit.py --json <out> (docs/audit/03)",
    "python -m training.data_gen.audit exit 0",
    "tests and ruff pass: python -m pytest -q ; ruff check .",
)


@dataclass(frozen=True)
class Gate:
    name: str
    ok: bool
    detail: str


def read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _sql(rec: dict) -> str:
    return json.loads(rec["messages"][-1]["content"])["sql"]


def _question(rec: dict) -> str:
    return rec["messages"][1]["content"].split("## Question\n", 1)[-1].strip()


def _share_gate(name: str, value: float, lo: float, hi: float) -> Gate:
    return Gate(name, lo <= value <= hi, f"{value:.1%} (allowed {lo:.0%}-{hi:.0%})")


def _top(counter: Counter) -> str:
    if not counter:
        return "0 found"
    total = sum(counter.values())
    return f"{total} found, e.g. " + ", ".join(f"{k} x{v}" for k, v in counter.most_common(3))


def _manifest_gate(arm_dir: Path) -> Gate:
    path = arm_dir / "manifest.json"
    if not path.exists():
        return Gate("manifest present", False, f"missing {path.name}")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    bad = []
    for name in FILES:
        rows_file = arm_dir / f"{name}.jsonl"
        recorded = manifest.get("files", {}).get(name, {})
        if not rows_file.exists():
            bad.append(f"{name} missing")
        elif hashlib.sha256(rows_file.read_bytes()).hexdigest() != recorded.get("sha256"):
            bad.append(f"{name} sha256 differs")
    return Gate("manifest present, file hashes match", not bad, "; ".join(bad) or "all match")


def _default_definition_checks():
    import definition_audit  # scripts/audit, on sys.path above
    from training.data_gen.gates import definition_rules

    def from_gates(question: str, sql: str) -> list[str]:
        return definition_rules(question, sql)

    def from_audit(question: str, sql: str) -> list[str]:
        findings, _parsed = definition_audit.audit_question(question, sql)
        return [rule for _metric, rule, _reason in findings]

    return [from_gates, from_audit]


def check_arm(
    arm_dir: Path,
    *,
    golden: list,
    sqlglot_name: str | None,
    min_rows: int = B1_MIN_ROWS,
    definition_checks=None,
) -> list[Gate]:
    """All automatic gates for one arm folder. `golden` items need .id and .sql."""
    if definition_checks is None:
        definition_checks = _default_definition_checks()
    problems: list[str] = []

    def safe_rows(path: Path) -> list[dict]:
        try:
            return read_rows(path)
        except (ValueError, KeyError) as exc:  # a tampered or truncated file is a FAIL, not a crash
            problems.append(f"{path.name}: {exc}")
            return []

    files = {name: safe_rows(arm_dir / f"{name}.jsonl") for name in FILES}
    devlike = safe_rows(arm_dir / "val_devlike.jsonl")
    train = files["train"]
    n = max(len(train), 1)
    gates: list[Gate] = [
        Gate("all arm files parse as JSONL", not problems, "; ".join(problems) or "ok"),
        _manifest_gate(arm_dir),
    ]
    gates.append(Gate("size: train rows >= min", len(train) >= min_rows, f"{len(train)} rows"))

    buckets = Counter(shape_bucket(_sql(r), sqlglot_name) for r in train)
    joins = (buckets["join1"] + buckets["join2"]) / n
    gates.append(_share_gate("join share (1+ join)", joins, *JOIN_RANGE))
    gates.append(_share_gate("2+ join share", buckets["join2"] / n, *JOIN2_RANGE))
    single = buckets["single"] / n
    gates.append(Gate("single-table no-join share <= max", single <= SINGLE_MAX, f"{single:.1%}"))

    per_sql = Counter(norm_sql(_sql(r), sqlglot_name) for r in train)
    worst = max(per_sql.values(), default=0)
    gates.append(
        Gate("rows per distinct SQL <= max", worst <= B1_MAX_PER_SQL, f"max {worst} per SQL")
    )

    skeletons = Counter(b1_skeleton(_sql(r), sqlglot_name) for r in train)
    distinct = len(skeletons)
    top_share = max(skeletons.values(), default=0) / n
    gates.append(
        Gate(
            "distinct skeletons >= min",
            distinct >= B1_MIN_SKELETONS,
            f"{distinct} skeletons (min {B1_MIN_SKELETONS})",
        )
    )
    gates.append(
        Gate(
            "largest skeleton share < max",
            top_share < B1_MAX_SKELETON_SHARE,
            f"{top_share:.2%} (max {B1_MAX_SKELETON_SHARE:.0%})",
        )
    )

    per_tmpl = Counter(
        r["meta"]["template"] for r in train if shape_bucket(_sql(r), sqlglot_name) == "single"
    )
    worst_t = max(per_tmpl.values(), default=0)
    gates.append(
        Gate(
            "single-table rows per template <= cap",
            worst_t <= B1_SINGLE_TEMPLATE_CAP,
            f"max {worst_t} per template",
        )
    )

    idiom = sum(is_idiom(_sql(r), sqlglot_name) for r in train) / n
    gates.append(
        Gate("idiom/alias share <= cap", idiom <= B1_IDIOM_SHARE, f"{idiom:.1%} (cap 25%)")
    )

    golden_norms = [(g.id, norm_sql(g.sql, sqlglot_name)) for g in golden]
    twins: Counter = Counter()
    conflicts: Counter = Counter()
    for name in FILES:
        for rec in files[name]:
            sql, question = _sql(rec), _question(rec)
            gid = golden_twin(norm_sql(sql, sqlglot_name), golden_norms, B1_TWIN_RATIO)
            if gid is not None:
                twins[f"{name}:{gid}"] += 1
            for check in definition_checks:
                for rule in check(question, sql):
                    conflicts[f"{name}:{rule}"] += 1
    gates.append(Gate("golden twins = 0 (train, val, val_paraphrase)", not twins, _top(twins)))
    gates.append(Gate("definition conflicts = 0 (both rule sets)", not conflicts, _top(conflicts)))

    overlap = {r["meta"]["template"] for r in train} & {r["meta"]["template"] for r in files["val"]}
    gates.append(Gate("val is template-disjoint from train", not overlap, f"{len(overlap)} shared"))

    non_dev = [r for r in devlike if split_of(r["meta"]["template"]) != "dev"]
    if not devlike:
        detail = "missing or empty (build: python -m training.data_gen.devlike_val --arm B1)"
    else:
        detail = f"{len(devlike)} rows, {len(non_dev)} not dev"
    gates.append(Gate("val_devlike present and dev-only", bool(devlike) and not non_dev, detail))
    return gates


def _golden_items():
    from t2sql.validation.golden import load_all_golden

    return load_all_golden(REPO / "data" / "eval" / "golden")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("arm_dir", type=Path)
    parser.add_argument("--min-rows", type=int, default=B1_MIN_ROWS)
    args = parser.parse_args(argv)
    arm_dir = args.arm_dir if args.arm_dir.is_absolute() else REPO / args.arm_dir
    gates = check_arm(
        arm_dir,
        golden=_golden_items(),
        sqlglot_name=profile_sqlglot_name(),
        min_rows=args.min_rows,
    )
    for gate in gates:
        print(f"{'PASS' if gate.ok else 'FAIL'}  {gate.name}: {gate.detail}")
    for item in MANUAL:
        print(f"MANUAL  {item}")
    failed = [g for g in gates if not g.ok]
    print(f"{len(gates) - len(failed)} PASS, {len(failed)} FAIL (target {B1_TARGET_ROWS} rows)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
