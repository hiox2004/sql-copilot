"""Leakage and safety audit for data/training/*.jsonl (no model, no database).

Usage:  python -m training.data_gen.audit [--dir DIR]
Exits 1 if any check finds a violation; kind-share drift is printed as WARN and never fails.
Checks (per file unless noted):
  near_golden      training question with difflib ratio > 0.9 to any golden or unanswerable question
  golden_shape     SQL shape (sql_shape) that also appears in the golden set
  pii              a pii-only column name in any context's Tables section or in any SQL
  now_call         NOW() in an assistant SQL or a question (the system prompt may mention it)
  duplicates       identical rows within a file
  json             assistant answer parses; sql present unless the row is an abstention
  guard            SQL that fails guard_sql (read-only, allowed tables, blocked columns)
  assumptions      each assumption <= 140 chars and mentions no pii column name
  repair_in_pool   repair rows: final SQL is one of the verified pool SQLs (pool.jsonl)
  template_key     every row carries a non-empty meta.template
  token_budget     estimated prompt tokens (system+user chars / 3.5, + 512 answer) <= 4096
  val_leak         a val template also present in train
  val_paraphrase   held-out paraphrase questions do not appear in train; non-empty when train
                   has paraphrase rows
  curve_nested     train_25 / train_50 must be subsets of train
  arms_comparable  with --arms-root: every arm has the same val and val_paraphrase rows
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from collections import Counter
from pathlib import Path

from t2sql.core.config import REPO_ROOT

NEAR_DUPLICATE = 0.9
EXAMPLES_SHOWN = 3
CONTEXT_TOKENS = 4096  # serving llama-server -c
ANSWER_RESERVE = 512  # tokens reserved for the answer
CHARS_PER_TOKEN = 3.5  # rough estimate used for the budget check
MAX_ASSUMPTION_CHARS = 140
GOLDEN_DIR = REPO_ROOT / "data" / "eval" / "golden"
UNANSWERABLE = REPO_ROOT / "data" / "eval" / "unanswerable.yaml"
TRAIN_FILES = ["train", "val", "val_paraphrase", "train_25", "train_50"]
_NOW_CALL = re.compile(r"\bnow\s*\(", re.IGNORECASE)


def load_rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def user_text(row: dict) -> str:
    return row["messages"][1]["content"]


def question_of(row: dict) -> str:
    return user_text(row).split("## Question\n", 1)[-1].strip()


def norm_question(text: str) -> str:
    return " ".join(text.lower().split())


def context_of(row: dict) -> str:
    return user_text(row).split("## Question\n", 1)[0]


def answer_of(row: dict) -> dict:
    return json.loads(row["messages"][-1]["content"])


def sql_of(row: dict) -> str | None:
    """SQL of the answer, or None for an abstention (no sql key)."""
    try:
        sql = answer_of(row).get("sql")
    except (ValueError, AttributeError):
        return None
    return sql if isinstance(sql, str) and sql else None


def tables_section(context: str) -> str:
    start = context.find("## Tables")
    if start < 0:
        return ""
    end = context.find("## Business metrics", start)
    return context[start:end] if end > 0 else context[start:]


def golden_questions_and_shapes(dialect_name: str | None) -> tuple[list[str], set[str]]:
    import yaml
    from training.data_gen.verify import load_golden_references

    shapes, questions = load_golden_references(GOLDEN_DIR, dialect_name)
    data = yaml.safe_load(UNANSWERABLE.read_text(encoding="utf-8"))
    extra = [norm_question(item["question"]) for item in data.get("items", [])]
    return questions + extra, shapes


def pii_names(pii_cols: set[tuple[str, str]], all_columns: set[str]) -> set[str]:
    """pii column names that are not also a non-pii column name (ambiguous names are skipped)."""
    names = {col.lower() for _, col in pii_cols}
    return names - {c.lower() for c in all_columns}


def check_near_golden(rows: list[dict], golden: list[str]) -> list[str]:
    problems = []
    for row in rows:
        q = norm_question(question_of(row))
        for g in golden:
            matcher = difflib.SequenceMatcher(None, q, g)
            if matcher.quick_ratio() > NEAR_DUPLICATE and matcher.ratio() > NEAR_DUPLICATE:
                problems.append(f"{question_of(row)!r} ~ {g!r}")
                break
    return problems


def check_golden_shape(rows: list[dict], shapes: set[str], sqlglot_name: str | None) -> list[str]:
    from training.data_gen.verify import sql_shape

    out = []
    for r in rows:
        sql = sql_of(r)
        if sql and sql_shape(sql, sqlglot_name) in shapes:
            out.append(sql)
    return out


def check_pii(rows: list[dict], names: set[str], sqlglot_name: str | None) -> list[str]:
    """Name match: a pii-only column name anywhere in a Tables section or in the SQL."""
    import sqlglot
    from sqlglot import exp

    problems = []
    for row in rows:
        hit = [
            n
            for n in names
            if re.search(rf"\b{re.escape(n)}\b", tables_section(context_of(row)), re.IGNORECASE)
        ]
        sql = sql_of(row)
        if sql:
            tree = sqlglot.parse_one(sql, read=sqlglot_name)
            hit += sorted({c.name.lower() for c in tree.find_all(exp.Column)} & names)
        if hit:
            problems.append(f"{question_of(row)!r} -> {sorted(set(hit))}")
    return problems


def check_now(rows: list[dict]) -> list[str]:
    return [
        question_of(r)
        for r in rows
        if _NOW_CALL.search(sql_of(r) or "") or _NOW_CALL.search(question_of(r))
    ]


def check_duplicates(rows: list[dict]) -> list[str]:
    lines = [json.dumps(r, sort_keys=True, ensure_ascii=False) for r in rows]
    counts = Counter(lines)
    return [f"{n} copies: {question_of(json.loads(line))!r}" for line, n in counts.items() if n > 1]


def check_json(rows: list[dict]) -> list[str]:
    """Answer parses as JSON with an assumptions list; sql needed unless abstain."""
    problems = []
    for row in rows:
        try:
            answer = answer_of(row)
        except (ValueError, TypeError, KeyError, IndexError):
            problems.append(f"unparsable answer: {question_of(row)!r}")
            continue
        if not isinstance(answer, dict) or not isinstance(answer.get("assumptions"), list):
            problems.append(f"no assumptions list: {question_of(row)!r}")
            continue
        is_abstain = row.get("meta", {}).get("kind") == "abstain"
        if not is_abstain and sql_of(row) is None:
            problems.append(f"no sql: {question_of(row)!r}")
    return problems


def check_guard(rows: list[dict], guard_kwargs: dict) -> list[str]:
    from t2sql.validation.guard import guard_sql

    problems = []
    for row in rows:
        sql = sql_of(row)
        if sql is None:
            continue
        try:
            guard_sql(sql, **guard_kwargs)
        except Exception as exc:  # GuardViolation or parse error: both are failures here
            problems.append(f"{question_of(row)!r}: {exc}")
    return problems


def check_assumptions(rows: list[dict], names: set[str]) -> list[str]:
    problems = []
    for row in rows:
        try:
            items = answer_of(row).get("assumptions") or []
        except (ValueError, AttributeError):
            continue
        for text in items:
            words = set(re.findall(r"[a-z_]+", str(text).lower()))
            if len(str(text)) > MAX_ASSUMPTION_CHARS:
                problems.append(f"{len(str(text))} chars: {question_of(row)!r}")
            elif words & names:
                problems.append(f"pii name in assumption: {question_of(row)!r} -> {text!r}")
    return problems


def check_repair_in_pool(rows: list[dict], pool_sqls: set[str]) -> list[str]:
    problems = []
    for row in rows:
        if row.get("meta", {}).get("kind") != "repair":
            continue
        sql = sql_of(row)
        if sql is None or norm_sql(sql) not in pool_sqls:
            problems.append(f"repair target not in verified pool: {question_of(row)!r}")
    return problems


def norm_sql(sql: str) -> str:
    return " ".join(sql.lower().split()).rstrip(";")


def check_template_key(rows: list[dict]) -> list[str]:
    return [
        question_of(r) or "<no question>"
        for r in rows
        if not str((r.get("meta") or {}).get("template") or "").strip()
    ]


def prompt_tokens(row: dict) -> float:
    """Estimated prompt tokens: system+user text at CHARS_PER_TOKEN, plus the answer reserve."""
    chars = sum(len(m["content"]) for m in row["messages"][:-1])
    return chars / CHARS_PER_TOKEN + ANSWER_RESERVE


def max_prompt_tokens(rows: list[dict]) -> float:
    return max((prompt_tokens(r) for r in rows), default=0.0)


def check_token_budget(rows: list[dict]) -> list[str]:
    return [
        f"{prompt_tokens(r):.0f} > {CONTEXT_TOKENS}: {question_of(r)!r}"
        for r in rows
        if prompt_tokens(r) > CONTEXT_TOKENS
    ]


def check_val_paraphrase_nonempty(train: list[dict], held: list[dict]) -> list[str]:
    has_para = any((r.get("meta") or {}).get("kind") == "paraphrase" for r in train)
    if has_para and not held:
        return ["val_paraphrase is empty but train has paraphrase rows"]
    return []


def check_val_leak(train: list[dict], val: list[dict]) -> list[str]:
    train_t = {r["meta"]["template"] for r in train}
    return sorted({r["meta"]["template"] for r in val} & train_t)


def check_val_paraphrase(train: list[dict], held: list[dict]) -> list[str]:
    train_q = {norm_question(question_of(r)) for r in train}
    return [question_of(r) for r in held if norm_question(question_of(r)) in train_q]


def check_curve_nested(train: list[dict], subset: list[dict]) -> list[str]:
    keys = {json.dumps(r, sort_keys=True, ensure_ascii=False) for r in train}
    return [
        question_of(r)
        for r in subset
        if json.dumps(r, sort_keys=True, ensure_ascii=False) not in keys
    ]


def kind_share_warnings(train: list[dict]) -> list[str]:
    """Warn (never fail) when a kind's share of train drifts from TARGET_SHARES."""
    from training.data_gen.build_dataset import SHARE_TOLERANCE, TARGET_SHARES

    if not train:
        return []
    kinds = Counter(r["meta"]["kind"] for r in train)
    warns = []
    for kind, target in TARGET_SHARES.items():
        actual = kinds.get(kind, 0) / len(train)
        if abs(actual - target) > SHARE_TOLERANCE:
            warns.append(f"{kind}: actual {actual:.2f} vs target {target:.2f}")
    return warns


def run_audit(data_dir: Path) -> list[tuple[str, int, list[str]]]:
    """Return (check name, rows checked, problems) for every check."""
    from t2sql.core.profile import load_profile
    from t2sql.dialects import get_dialect
    from t2sql.retrieval.dictionary import load_dictionary

    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    dialect = get_dialect(profile.dialect)
    guard_kwargs = {
        "dialect": dialect,
        "allowed_tables": set(dictionary.tables),
        "blocked_columns": dictionary.blocked_columns(),
    }
    pii_cols = set(dictionary.blocked_columns())
    all_columns = {c for t in dictionary.tables.values() for c in t.columns}
    names = pii_names(pii_cols, all_columns)
    golden, shapes = golden_questions_and_shapes(dialect.sqlglot_name)

    data: dict[str, list[dict]] = {}
    results: list[tuple[str, int, list[str]]] = []
    for name in TRAIN_FILES:
        path = data_dir / f"{name}.jsonl"
        if not path.exists():
            if name in ("train", "val"):
                results.append((f"file:{name}", 0, [f"missing {path}"]))
            continue
        data[name] = load_rows(path)
    train_rows = data.get("train", [])
    for name, rows in data.items():
        results.append((f"template_key:{name}", len(rows), check_template_key(rows)))
        results.append((f"token_budget:{name}", len(rows), check_token_budget(rows)))
        results.append((f"near_golden:{name}", len(rows), check_near_golden(rows, golden)))
        results.append(
            (
                f"golden_shape:{name}",
                len(rows),
                check_golden_shape(rows, shapes, dialect.sqlglot_name),
            )
        )
        results.append((f"pii:{name}", len(rows), check_pii(rows, names, dialect.sqlglot_name)))
        results.append((f"now_call:{name}", len(rows), check_now(rows)))
        results.append((f"duplicates:{name}", len(rows), check_duplicates(rows)))
        results.append((f"json:{name}", len(rows), check_json(rows)))
        results.append((f"guard:{name}", len(rows), check_guard(rows, guard_kwargs)))
        results.append((f"assumptions:{name}", len(rows), check_assumptions(rows, names)))
    pool_path = data_dir / "pool.jsonl"
    if not pool_path.exists():  # arm directories use the shared pool
        pool_path = REPO_ROOT / "data" / "training" / "pool.jsonl"
    if "train" in data:
        if pool_path.exists():
            pool_sqls = {
                norm_sql(json.loads(line)["sql"])
                for line in pool_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            }
        else:
            pool_sqls = set()
        repairs = [r for r in train_rows if r.get("meta", {}).get("kind") == "repair"]
        problems = check_repair_in_pool(repairs, pool_sqls)
        if repairs and not pool_path.exists():
            problems.insert(0, f"pool missing: {pool_path}")
        results.append(("repair_in_pool", len(repairs), problems))
    if "val" in data and train_rows:
        results.append(("val_leak", len(data["val"]), check_val_leak(train_rows, data["val"])))
    if train_rows:
        held = data.get("val_paraphrase", [])
        problems = check_val_paraphrase(train_rows, held)
        problems += check_val_paraphrase_nonempty(train_rows, held)
        results.append(("val_paraphrase", len(held), problems))
    for name in ("train_25", "train_50"):
        if name in data and train_rows:
            results.append(
                (
                    f"curve_nested:{name}",
                    len(data[name]),
                    check_curve_nested(train_rows, data[name]),
                )
            )
    return results


def print_summary(results: list[tuple[str, int, list[str]]]) -> None:
    width = max(len(name) for name, _, _ in results) + 2
    print(f"{'check':<{width}}{'rows':>8}{'problems':>10}  status")
    for name, rows, problems in results:
        status = "ok" if not problems else "FAIL"
        print(f"{name:<{width}}{rows:>8}{len(problems):>10}  {status}")
        for item in problems[:EXAMPLES_SHOWN]:
            print(f"    - {item}")


def check_arms_comparable(arms: dict[str, dict[str, list[dict]]]) -> list[str]:
    """Every arm must have the same val and val_paraphrase rows (same rows, same order)."""
    if len(arms) < 2:
        return []
    names = sorted(arms)
    base = arms[names[0]]
    problems = []
    for name in names[1:]:
        for split in ("val", "val_paraphrase"):
            a = sorted(json.dumps(r, sort_keys=True) for r in base.get(split, []))
            b = sorted(json.dumps(r, sort_keys=True) for r in arms[name].get(split, []))
            if a != b:
                problems.append(
                    f"{name} {split} differs from {names[0]} ({len(b)} vs {len(a)} rows)"
                )
    return problems


def load_arms(root: Path) -> dict[str, dict[str, list[dict]]]:
    arms = {}
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        if (d / "val.jsonl").exists():
            arms[d.name] = {
                split: load_rows(d / f"{split}.jsonl")
                for split in ("val", "val_paraphrase")
                if (d / f"{split}.jsonl").exists()
            }
    return arms


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", default=str(REPO_ROOT / "data" / "training"))
    parser.add_argument("--arms-root", help="directory of arm folders to compare (arms_comparable)")
    args = parser.parse_args()
    data_dir = Path(args.dir)
    results = run_audit(data_dir)
    if args.arms_root:
        arms = load_arms(Path(args.arms_root))
        problems = check_arms_comparable(arms)
        results.append(("arms_comparable", len(arms), problems))
    print_summary(results)
    train_path = data_dir / "train.jsonl"
    if train_path.exists():
        train = load_rows(train_path)
        for warn in kind_share_warnings(train):
            print(f"WARN kind share {warn} (not a failure)")
        print(
            f"max estimated prompt tokens (train): {max_prompt_tokens(train):.0f}"
            f" of {CONTEXT_TOKENS}"
        )
    failed = sum(1 for _, _, problems in results if problems)
    print(f"\n{len(results)} checks, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
