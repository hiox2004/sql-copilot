"""Compare the QUESTION style of golden items (dev+test) with training questions.

Read-only. Prints per-group measurements and the golden items least like any training question.
Usage: python scripts/audit/question_style_audit.py [--top 15]
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

from t2sql.retrieval.dictionary import load_dictionary  # noqa: E402
from t2sql.validation.golden import load_all_golden  # noqa: E402
from t2sql.validation.splits import split_of  # noqa: E402

GOLDEN_DIR = REPO / "data" / "eval" / "golden"
DICT_PATH = REPO / "data" / "dictionaries" / "saas.yaml"
ARMS = {
    "A1": REPO / "data" / "training" / "arms" / "A1" / "train.jsonl",
    "A3": REPO / "data" / "training" / "arms" / "A3" / "train.jsonl",
}

IMPERATIVE = {
    "show",
    "list",
    "give",
    "return",
    "count",
    "find",
    "get",
    "compute",
    "calculate",
    "display",
    "tell",
    "provide",
    "rank",
    "sum",
    "name",
    "identify",
    "break",
    "group",
    "report",
    "pull",
    "total",
    "measure",
    "compare",
    "summarize",
    "summarise",
    "fetch",
    "select",
    "retrieve",
    "tabulate",
    "bucket",
    "check",
    "output",
    "order",
    "sort",
}
WH = {"what", "which", "who", "when", "where", "why", "how"}
STOP = set(
    "the a an of in for and to is are me by each per with that from on all do does it their "
    "our my you i be as at or was were this these those there".split()
)
WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
CLAUSE_SEP = re.compile(
    r",|;|\band\b|\bor\b|\bbut\b|\bwho\b|\bthat\b|\bwhich\b|\bwhere\b|\bwith\b|\bwhose\b|"
    r"\bfor each\b|\bgrouped\b|\bsorted\b|\bordered\b|\bbroken down\b|\bsplit\b|\bby\b",
    re.I,
)
COLUMN_NAMED = re.compile(
    r"\bcolumns?\b[^.?!]{0,60}\b(named|called)\b|\b(named|called)\b[^.?!]{0,40}\bcolumns?\b"
    r"|\bcolumns?\s*:|\breturn (one |two |three |the )?columns?\b",
    re.I,
)
ROUNDING = re.compile(r"round|decimal|dollar|\$|percent|%|cents|two places|whole number", re.I)
TIME = re.compile(
    r"\b(last|past|since|between|during|before|after|until|through|today|yesterday|this|"
    r"previous|monthly|per month|by month|per day|by day|daily|weekly|quarter|year|month|week|"
    r"days?|months?|weeks?|hours?|in \d{4}|from .{1,30} to)\b|\d{4}-\d{2}|\b(19|20)\d{2}\b",
    re.I,
)
BUSINESS = re.compile(
    r"\b(mrr|revenue|churn\w*|active|enterprise|customers?|open tickets?|subscriptions?|"
    r"recurring|orders?|invoices?|logins?|payments?)\b",
    re.I,
)


def question_of(row: dict) -> str | None:
    content = row["messages"][1]["content"]
    idx = content.find("## Question")
    if idx < 0:
        return None
    return content[idx + len("## Question") :].strip()


def load_training() -> dict[str, list[tuple[str, str]]]:
    """group -> [(question, arm)], deduplicated by question text within each group."""
    groups: dict[str, dict[str, str]] = {
        "train_template": {},
        "train_paraphrase": {},
        "train_other(A3 only)": {},
    }
    for arm, path in ARMS.items():
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            q = question_of(row)
            if not q:
                continue
            kind = row["meta"].get("kind")
            if kind == "template":
                g = "train_template"
            elif kind == "paraphrase":
                g = "train_paraphrase"
            else:
                g = "train_other(A3 only)"
            groups[g].setdefault(q, arm)
    return {g: sorted(d.items()) for g, d in groups.items()}


def features(q: str, names: set[str], snake: set[str]) -> dict[str, object]:
    words = q.split()
    lowered = q.lower()
    first = (WORD.findall(lowered) or [""])[0]
    if first in WH:
        if lowered.startswith(("how many", "how much")):
            first_cat = "how many/much"
        elif first in ("what", "which"):
            first_cat = first
        else:
            first_cat = "other wh"
    elif first in IMPERATIVE:
        first_cat = "imperative verb"
    elif lowered.startswith(("can you", "could you", "i want", "i need", "please", "i'd like")):
        first_cat = "polite/first person"
    elif first in ("for", "per", "of", "across", "among", "in", "on", "by", "during"):
        first_cat = "preposition opener (For each ...)"
    else:
        first_cat = "other"
    tokens = set(WORD.findall(lowered))
    seps = len(CLAUSE_SEP.findall(q))
    names_hit = {n for n in names if re.search(rf"\b{re.escape(n)}\b", lowered)}
    return {
        "words": len(words),
        "first": first_cat,
        "column_named": bool(COLUMN_NAMED.search(q)),
        "rounding": bool(ROUNDING.search(q)),
        "time_window": bool(TIME.search(q)),
        "business_term": bool(BUSINESS.search(q)),
        "schema_name_any": bool(names_hit),
        "schema_snake": any(n in snake for n in names_hit),
        "multi_clause": seps >= 2,
        "ends_q": q.rstrip().endswith("?"),
        "ends_period": q.rstrip().endswith("."),
        "has_comma": "," in q,
        "has_digit": bool(re.search(r"\d", q)),
        "has_quote": bool(re.search(r"[\"'`]", q)),
        "lowercase_start": q[:1].islower(),
        "tokens": tokens - STOP,
    }


def summarise(rows: list[dict[str, object]]) -> dict[str, object]:
    n = len(rows)

    def pct(key: str) -> float:
        return round(100.0 * sum(bool(r[key]) for r in rows) / n, 1)

    words = sorted(int(r["words"]) for r in rows)
    first = Counter(str(r["first"]) for r in rows)
    return {
        "n": n,
        "words p10/median/p90/mean": (
            words[int(0.1 * (n - 1))],
            statistics.median(words),
            words[int(0.9 * (n - 1))],
            round(statistics.mean(words), 1),
        ),
        "first_word_%": {k: round(100 * v / n, 1) for k, v in first.most_common()},
        "names_output_column_%": pct("column_named"),
        "rounding/dollar/percent_%": pct("rounding"),
        "explicit_time_window_%": pct("time_window"),
        "business_term_%": pct("business_term"),
        "schema_name_any_%": pct("schema_name_any"),
        "schema_snake_case_%": pct("schema_snake"),
        "multi_clause_%": pct("multi_clause"),
        "ends_question_mark_%": pct("ends_q"),
        "ends_period_%": pct("ends_period"),
        "has_comma_%": pct("has_comma"),
        "has_digit_%": pct("has_digit"),
        "has_quote_%": pct("has_quote"),
        "lowercase_start_%": pct("lowercase_start"),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--top", type=int, default=15)
    args = parser.parse_args()

    dictionary = load_dictionary(DICT_PATH)
    names: set[str] = set(dictionary.tables)
    for table in dictionary.tables.values():
        names.update(table.columns)
    names = {n.lower() for n in names if len(n) >= 3}
    snake = {n for n in names if "_" in n}

    golden = load_all_golden(GOLDEN_DIR)
    dev_test = [g for g in golden if split_of(g.template) in ("dev", "test")]
    train = load_training()

    groups: dict[str, list[str]] = {
        "GOLDEN dev+test": [g.question for g in dev_test],
    }
    for name, items in train.items():
        groups[name] = [q for q, _ in items]
    feats = {g: [features(q, names, snake) for q in qs] for g, qs in groups.items()}

    print("MEASURED: question style per group (regex/heuristic features, see script)")
    for g in groups:
        print(f"\n== {g}")
        for k, v in summarise(feats[g]).items():
            print(f"  {k}: {v}")

    # Nearest training question for each golden item (token Jaccard, stopwords removed).
    unique: dict[str, set[str]] = {}
    for name in train:
        for q in groups[name]:
            unique.setdefault(q, set())
    for q in unique:
        unique[q] = features(q, names, snake)["tokens"]  # type: ignore[assignment]
    scored = []
    for g, f in zip(dev_test, feats["GOLDEN dev+test"], strict=True):
        best_q, best = "", -1.0
        gt = f["tokens"]
        for q, toks in unique.items():
            union = gt | toks  # type: ignore[operator]
            j = len(gt & toks) / len(union) if union else 0.0  # type: ignore[operator]
            if j > best:
                best, best_q = j, q
        scored.append((best, g, best_q))
    scored.sort(key=lambda t: t[0])

    print(
        f"\nMEASURED: {len(unique)} unique training questions; golden median max-Jaccard = "
        f"{statistics.median(s for s, _, _ in scored):.3f}"
    )
    print(f"\n== {args.top} golden items with LOWEST max token-Jaccard vs any training question")
    for score, g, best_q in scored[: args.top]:
        print(f"- [{score:.2f}] {g.id} ({split_of(g.template)}): {g.question}")
        print(f"      nearest train: {best_q}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
