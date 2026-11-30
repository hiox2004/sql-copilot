"""Leak and duplicate audit for training arms (A1, A2, A3) against the golden set.

Read-only: reads data/training/arms/<ARM>/*.jsonl and data/eval/golden/*.yaml, prints a JSON
summary. Checks: golden overlap by SQL (exact, near), by question (near), by template;
val-vs-train template sharing; duplicates inside train; literal overlap with golden answers.

Usage: python scripts/audit/leak_audit.py [--json OUT] [--write-heldout PATH]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path

import sqlglot
import yaml
from sqlglot import exp

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from t2sql.dialects import get_dialect  # noqa: E402
from t2sql.validation.golden import load_all_golden  # noqa: E402
from t2sql.validation.splits import split_of  # noqa: E402

ARMS = ["A1", "A2", "A3"]
ARM_FILES = ["train.jsonl", "val.jsonl", "val_paraphrase.jsonl"]
PINNED_DATE = "2026-11-05 12:00:00+00"
HELDOUT_SALT = "heldout-v1"
HELDOUT_PERCENT = 10

# Dialect name comes from the project profile, so this file does not hard-code it.
_PROFILE = yaml.safe_load((ROOT / "data" / "profiles" / "saas.yaml").read_text(encoding="utf-8"))
DIALECT = get_dialect(_PROFILE["dialect"]).sqlglot_name

_TOKEN = re.compile(r"[a-z0-9]+")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_QUESTION_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_QUESTION_ID = re.compile(r"(?<![\w.])\d{2,}(?![\w.])")


def norm_sql(sql: str) -> str:
    try:
        return sqlglot.parse_one(sql, read=DIALECT).sql(dialect=DIALECT)
    except sqlglot.errors.SqlglotError:
        return " ".join(sql.lower().split())


def tokens(text: str) -> frozenset[str]:
    return frozenset(_TOKEN.findall(text.lower()))


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b)


def ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def literal_set(sql_norm: str) -> set[tuple[str, str]]:
    """(category, value) for every literal node. Categories: date, id, num, value."""
    out: set[tuple[str, str]] = set()
    if not sql_norm:
        return out
    try:
        tree = sqlglot.parse_one(sql_norm, read=DIALECT)
    except sqlglot.errors.SqlglotError:
        return out
    for lit in tree.find_all(exp.Literal):
        val = lit.this
        if val == PINNED_DATE:
            continue  # pinned "today" appears in almost every query by design
        if lit.is_string:
            if _ISO_DATE.match(val):
                out.add(("date", val[:10]))
            else:
                out.add(("value", val))
        elif val.isdigit() and int(val) >= 10:
            out.add(("id", val))
        else:
            out.add(("num", val))
    return out


def question_literals(question: str) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for m in _QUESTION_DATE.finditer(question):
        out.add(("date", m.group(0)))
    for m in _QUESTION_ID.finditer(question):
        out.add(("id", m.group(0)))
    return out


def parse_row(line: str) -> dict:
    obj = json.loads(line)
    msgs = obj["messages"]
    user = next(m["content"] for m in msgs if m["role"] == "user")
    asst = next(m["content"] for m in msgs if m["role"] == "assistant")
    question = user.split("## Question", 1)[1].strip() if "## Question" in user else ""
    try:
        sql = json.loads(asst)["sql"]
    except (json.JSONDecodeError, KeyError, TypeError):
        sql = ""
    return {
        "question": question,
        "sql": sql,
        "sql_norm": norm_sql(sql) if sql else "",
        "template": obj["meta"].get("template", ""),
        "kind": obj["meta"].get("kind", ""),
        "digest": hashlib.sha256(json.dumps(msgs, sort_keys=True).encode()).hexdigest(),
    }


def load_arm(arm: str, fname: str) -> list[dict]:
    path = ROOT / "data" / "training" / "arms" / arm / fname
    rows = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip():
            r = parse_row(line)
            r["id"] = f"{arm}/{fname}:L{lineno}"
            rows.append(r)
    return rows


def heldout_of(template: str) -> bool:
    digest = hashlib.sha256(f"{HELDOUT_SALT}:{template}".encode()).digest()
    return digest[0] * 100 // 256 < HELDOUT_PERCENT


def uf_clusters(n: int, pairs: list[tuple[int, int]]) -> list[list[int]]:
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in pairs:
        parent[find(a)] = find(b)
    groups: dict[int, list[int]] = defaultdict(list)
    for i in range(n):
        groups[find(i)].append(i)
    return [g for g in groups.values() if len(g) > 1]


def golden_records() -> list[dict]:
    out = []
    for g in load_all_golden(ROOT / "data" / "eval" / "golden"):
        sql_norm = norm_sql(g.sql)
        out.append(
            {
                "id": g.id,
                "template": g.template,
                "split": split_of(g.template),
                "question": g.question,
                "sql_norm": sql_norm,
                "tokens": tokens(g.question),
                "literals": literal_set(sql_norm),
            }
        )
    return out


def _near_sql(a: str, b: str) -> bool:
    sm = SequenceMatcher(None, a, b)
    return sm.real_quick_ratio() > 0.9 and sm.quick_ratio() > 0.9 and sm.ratio() > 0.9


def _near_question(a: str, b: str) -> bool:
    return SequenceMatcher(None, a, b).ratio() > 0.85


def golden_overlap(rows_by_file: dict[str, list[dict]], g_rows: list[dict]) -> dict:
    # Work on DISTINCT SQL / question strings: many rows share text, and the all-pairs loop over
    # rows x golden is what made the first version too slow.
    g_by_sql: dict[str, list[dict]] = defaultdict(list)
    for g in g_rows:
        g_by_sql[g["sql_norm"]].append(g)
    sql_match_cache: dict[str, tuple[list[dict], list[dict]]] = {}
    q_match_cache: dict[str, list[tuple[dict, float]]] = {}
    hits: dict = {"exact_sql": [], "near_sql": [], "near_question": [], "question_jaccard_only": 0}
    for rows in rows_by_file.values():
        for r in rows:
            if not r["sql_norm"]:
                continue
            if r["sql_norm"] not in sql_match_cache:
                exact = g_by_sql.get(r["sql_norm"], [])
                near = [
                    g
                    for g in g_rows
                    if g["sql_norm"] != r["sql_norm"] and _near_sql(r["sql_norm"], g["sql_norm"])
                ]
                sql_match_cache[r["sql_norm"]] = (exact, near)
            exact, near = sql_match_cache[r["sql_norm"]]
            hits["exact_sql"] += [(r["id"], g["id"], g["split"]) for g in exact]
            hits["near_sql"] += [(r["id"], g["id"], g["split"]) for g in near]
            if r["question"] not in q_match_cache:
                rt = tokens(r["question"])
                q_match_cache[r["question"]] = [
                    (g, round(jaccard(rt, g["tokens"]), 2))
                    for g in g_rows
                    if jaccard(rt, g["tokens"]) > 0.85
                ]
            for g, j in q_match_cache[r["question"]]:
                hits["question_jaccard_only"] += 1
                if _near_question(r["question"].lower(), g["question"].lower()):
                    hits["near_question"].append((r["id"], g["id"], g["split"], j))
    return hits


def train_duplicates(train: list[dict]) -> dict:
    digests = Counter(r["digest"] for r in train)
    sql_counts = Counter(r["sql_norm"] for r in train)
    hist = Counter(min(c, 6) for c in sql_counts.values())
    by_sql: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(train):
        by_sql[r["sql_norm"]].append(i)
    pairs: list[tuple[int, int]] = []
    for idxs in by_sql.values():
        for a in range(len(idxs)):
            for b in range(a + 1, len(idxs)):
                ta, tb = tokens(train[idxs[a]]["question"]), tokens(train[idxs[b]]["question"])
                if jaccard(ta, tb) > 0.8:
                    pairs.append((idxs[a], idxs[b]))
    clusters = uf_clusters(len(train), pairs)
    return {
        "exact_duplicate_rows": sum(c - 1 for c in digests.values() if c > 1),
        "distinct_sql": len(sql_counts),
        "sql_rows_histogram": {(str(k) if k < 6 else "6+"): hist[k] for k in sorted(hist)},
        "question_clusters_same_sql_jaccard_gt_0_8": len(clusters),
        "rows_in_question_clusters": sum(len(c) for c in clusters),
        "largest_cluster": max((len(c) for c in clusters), default=0),
    }


def literal_overlap(rows_by_file: dict[str, list[dict]], g_rows: list[dict]) -> dict:
    g_lits: set[tuple[str, str]] = set()
    for g in g_rows:
        g_lits |= g["literals"]
    per_cat_file: Counter = Counter()
    value_rows: dict[str, set[str]] = defaultdict(set)
    for fname, rows in rows_by_file.items():
        for r in rows:
            lits = literal_set(r["sql_norm"]) | question_literals(r["question"])
            for lit in lits & g_lits:
                per_cat_file[f"{lit[0]}|{fname}"] += 1
                value_rows[f"{lit[0]}:{lit[1]}"].add(f"{fname}:{r['id']}")
    return {
        "rows_per_category_and_file": dict(sorted(per_cat_file.items())),
        "distinct_values_hit": {k: len(v) for k, v in sorted(value_rows.items())},
        "date_and_id_rows": {
            k: sorted(v) for k, v in sorted(value_rows.items()) if k.startswith(("date:", "id:"))
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", type=Path, help="write full summary JSON here")
    ap.add_argument("--write-heldout", type=Path, help="write held-out template list here")
    args = ap.parse_args()

    g_rows = golden_records()
    g_templates = {
        s: sorted({g["template"] for g in g_rows if g["split"] == s}) for s in ("dev", "test")
    }
    summary: dict = {
        "golden": {
            "items": len(g_rows),
            "dev": sum(g["split"] == "dev" for g in g_rows),
            "test": sum(g["split"] == "test" for g in g_rows),
            "templates_dev": len(g_templates["dev"]),
            "templates_test": len(g_templates["test"]),
        },
        "arms": {},
    }
    all_train_templates: set[str] = set()

    for arm in ARMS:
        rows_by_file = {f: load_arm(arm, f) for f in ARM_FILES}
        train = rows_by_file["train.jsonl"]
        val = rows_by_file["val.jsonl"]
        vpara = rows_by_file["val_paraphrase.jsonl"]
        train_t = {r["template"] for r in train}
        all_train_templates |= train_t
        summary["arms"][arm] = {
            "rows": {f: len(v) for f, v in rows_by_file.items()},
            "golden_overlap": golden_overlap(rows_by_file, g_rows),
            "template_overlap_with_golden": {
                f: {
                    "rows_template_in_golden_dev": sum(
                        r["template"] in g_templates["dev"] for r in rows
                    ),
                    "rows_template_in_golden_test": sum(
                        r["template"] in g_templates["test"] for r in rows
                    ),
                }
                for f, rows in rows_by_file.items()
            },
            "val_template_seen_in_train": {
                f: {
                    "rows": len(rows),
                    "seen": sum(r["template"] in train_t for r in rows),
                    "fraction": round(sum(r["template"] in train_t for r in rows) / len(rows), 3),
                }
                for f, rows in (("val.jsonl", val), ("val_paraphrase.jsonl", vpara))
            },
            "train_dups": train_duplicates(train),
            "literal_overlap": literal_overlap(rows_by_file, g_rows),
        }

    held = sorted(t for t in all_train_templates if heldout_of(t))
    summary["heldout_proposal"] = {
        "rule": f"sha256('{HELDOUT_SALT}:' + template) first byte * 100 // 256 < {HELDOUT_PERCENT}",
        "templates": len(held),
        "templates_total": len(all_train_templates),
        "per_arm_train_rows": {
            arm: {
                "held_out": sum(r["template"] in held for r in load_arm(arm, "train.jsonl")),
                "total": summary["arms"][arm]["rows"]["train.jsonl"],
            }
            for arm in ARMS
        },
    }
    if args.write_heldout:
        args.write_heldout.parent.mkdir(parents=True, exist_ok=True)
        args.write_heldout.write_text("\n".join(held) + "\n", encoding="utf-8")
    text = json.dumps(summary, indent=2, ensure_ascii=False)
    if args.json:
        args.json.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
