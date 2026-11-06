"""Rule-based question paraphrase augmentation for training rows (no model, deterministic).

augment_questions(rows, per_row=2, seed=0) returns NEW chat rows: same SQL and prompt context,
a rewritten question. Originals are never modified. Rules: synonym swaps from the dictionary,
polite/imperative/question-form rewrites, number words vs digits, casing variants.
Guards: no candidate mentions a PII column, candidates are deduped against the originals and
each other, candidates that nearly copy a golden (eval) question are dropped, and the output
never grows beyond 2x the input.
"""

from __future__ import annotations

import difflib
import json
import random
import re
from pathlib import Path

from t2sql.core.config import REPO_ROOT

GOLDEN_DIR = REPO_ROOT / "data" / "eval" / "golden"
DICTIONARY = REPO_ROOT / "data" / "dictionaries" / "saas.yaml"
NUMBER_WORDS = {"1": "one", "2": "two", "3": "three", "4": "four", "5": "five",
                "6": "six", "7": "seven", "10": "ten", "30": "thirty", "7 days": "seven days"}

# Question openers -> alternative openers (matched case-insensitively at the start).
OPENERS = [
    ("how many", ["What is the number of", "Give me the number of"]),
    ("list ", ["Show me ", "Give me a list of ", "Can you list "]),
    ("show ", ["List ", "Show me ", "Can you show "]),
    ("what is ", ["What are ", "Tell me "]),
    ("what are ", ["Give me ", "List "]),
    ("which ", ["Which of our "]),
]

STATIC_SWAPS = [
    ("last 30 days", ["past 30 days", "the last thirty days"]),
    ("last 7 days", ["past week", "the last seven days"]),
    ("per month", ["each month", "monthly"]),
    ("how much revenue", ["what is the total revenue", "what was the revenue"]),
]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower().rstrip("?.!"))


def _question(row: dict) -> str:
    user = row["messages"][1]["content"]
    return user.split("## Question\n", 1)[-1].strip()


def _with_question(row: dict, question: str) -> dict:
    new = json.loads(json.dumps(row))
    user = new["messages"][1]["content"]
    head = user.split("## Question\n", 1)[0]
    new["messages"][1]["content"] = head + "## Question\n" + question
    return new


def load_dictionary_synonyms(path: Path = DICTIONARY) -> list[tuple[str, list[str]]]:
    """(table, synonyms) pairs from the dictionary; synonyms of one table are interchangeable."""
    from t2sql.retrieval.dictionary import load_dictionary

    d = load_dictionary(path)
    return [(name, list(t.synonyms)) for name, t in d.tables.items() if t.synonyms]


def pii_words(path: Path = DICTIONARY) -> set[str]:
    from t2sql.retrieval.dictionary import load_dictionary

    d = load_dictionary(path)
    words = set()
    for _, col in d.blocked_columns():
        words.add(col.lower())
        words.add(col.lower().replace("_", " "))
    return words


def golden_questions(golden_dir: Path = GOLDEN_DIR) -> list[str]:
    import yaml

    out = []
    for path in sorted(golden_dir.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        out += [item["question"] for item in data.get("items", [])]
    return out


def _mentions(question: str, words: set[str]) -> bool:
    low = question.lower()
    return any(re.search(rf"\b{re.escape(w)}\b", low) for w in words)


def _variants(
    question: str, synonyms: list[tuple[str, list[str]]], rng: random.Random
) -> list[str]:
    """Deterministic candidate rewrites of one question (rng only orders the choices)."""
    cands: list[str] = []
    low = question.lower()
    for head, alts in OPENERS:
        if low.startswith(head):
            rest = question[len(head):]
            cands += [alt + rest for alt in alts]
    for old, alts in STATIC_SWAPS:
        if old in low:
            cands += [re.sub(re.escape(old), alt, question, flags=re.I) for alt in alts]
    for _, syns in synonyms:
        for word in syns:
            if re.search(rf"\b{re.escape(word)}\b", low):
                others = [s for s in syns if s != word]
                cands += [re.sub(rf"\b{re.escape(word)}\b", o, question, flags=re.I)
                          for o in others[:2]]
    for digit, word in NUMBER_WORDS.items():
        if re.search(rf"\b{re.escape(digit)}\b", question):
            cands.append(re.sub(rf"\b{re.escape(digit)}\b", word, question))
        elif re.search(rf"\b{re.escape(word)}\b", question):
            cands.append(re.sub(rf"\b{re.escape(word)}\b", digit, question))
    cands.append(question.lower())
    cands.append(question[:1].upper() + question[1:].lower())
    cands.append(f"Could you tell me: {question[:1].lower() + question[1:]}")
    cands = [c.strip() for c in cands if c.strip() and c.strip() != question]
    # Deterministic order: shuffle with the seeded rng, then the caller takes the first N.
    rng.shuffle(cands)
    return cands


def augment_questions(
    rows: list[dict],
    per_row: int = 2,
    seed: int = 0,
    *,
    synonyms: list[tuple[str, list[str]]] | None = None,
    pii: set[str] | None = None,
    golden: list[str] | None = None,
    max_growth: float = 2.0,
    golden_ratio: float = 0.9,
) -> list[dict]:
    """Return new rows (same SQL, new question). Never includes the originals."""
    syn = load_dictionary_synonyms() if synonyms is None else synonyms
    pii_set = pii_words() if pii is None else pii
    gold = [_norm(q) for q in (golden_questions() if golden is None else golden)]
    rng = random.Random(seed)
    originals = {_norm(_question(r)) for r in rows}
    budget = int(len(rows) * (max_growth - 1.0))
    seen = set(originals)
    # Candidate lists per row, then round-robin over rows so the cap does not favour early rows.
    pools: list[tuple[dict, list[str]]] = []
    for row in rows:
        q = _question(row)
        if _mentions(q, pii_set):
            continue
        pools.append((row, _variants(q, syn, rng)))
    out: list[dict] = []
    for _ in range(per_row):
        for row, cands in pools:
            if len(out) >= budget:
                return out
            while cands:
                cand = cands.pop(0)
                key = _norm(cand)
                if key in seen or _mentions(cand, pii_set):
                    continue
                if any(difflib.SequenceMatcher(None, key, g).ratio() > golden_ratio for g in gold):
                    continue
                seen.add(key)
                out.append(_with_question(row, cand))
                break
    return out
