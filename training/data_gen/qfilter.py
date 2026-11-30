"""Question filtering and selection for LLM-verbalized training candidates.

Input rows (one per verified SQL, written by training/data_gen/verbalize.py):
    {"sql": str, "tables": [str], "pattern": str,
     "candidates": [{"style": str, "question": str}, ...],
     "facts": [{"kind": str, "value": str}, ...]  (optional, from the newer verbalizer)}

Pipeline per row (deterministic, no model, no database):
  1. clean(): whitespace, markdown, numbering and quote cleanup (trailing punctuation kept).
  2. hard rejects with a reason: empty, too short/long, mojibake, SQL keywords, snake_case
     identifiers, raw table names, numbers not in the SQL, PII phrases, missing_fact (a WHERE /
     HAVING / LIMIT literal or number not stated in the question), boundary_word (">=" phrased
     as "above", and similar).
  3. golden guard: difflib ratio > 0.85 to any golden or unanswerable question (Jaccard prefilter).
  4. consistency pick (OmniSQL rule): char 3-5gram TF-IDF, rank by mean cosine to the other
     candidates of the same SQL (rounded to 2 decimals; ties go to the candidate stating more
     facts), keep at most `per_sql`, never two of the same style, and drop near-duplicates
     (difflib ratio > 0.92) of a question already kept for that SQL.
  5. skeleton cap: at most `skeleton_cap` kept questions per sql_shape() group.

Usage: python -m training.data_gen.qfilter --in data/training/verbalized.jsonl \
           --out data/training/verbalized_kept.jsonl
"""

from __future__ import annotations

import argparse
import difflib
import functools
import json
import math
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlglot
import yaml
from sqlglot import exp
from training.data_gen.gates import gate_reject, snake_leaks
from training.data_gen.verify import sql_shape

REPO = Path(__file__).resolve().parents[2]
DICTIONARY_PATH = REPO / "data" / "dictionaries" / "saas.yaml"
GOLDEN_GLOB = "data/eval/golden/*.yaml"
UNANSWERABLE_PATH = REPO / "data" / "eval" / "unanswerable.yaml"

MIN_WORDS = 3
MAX_WORDS = 60
GOLDEN_RATIO = 0.85
GOLDEN_JACCARD = 0.4  # prefilter: pairs below this token overlap are not compared
DUPLICATE_RATIO = 0.92
DEFAULT_SKELETON_CAP = 8

# Phrases that ask for personal values. Bare column words are NOT here: 'email' is also a normal
# table word ('email events'). Dictionary pii column phrases are added only when they have 2+ words.
PII_WORDS = (
    "password",
    "ssn",
    "social security",
    "credit card",
    "card number",
    "date of birth",
    "passport",
    "email address",
    "email addresses",
    "e-mail address",
    "e-mail addresses",
    "emails of",
    "phone number",
    "home address",
)

# Comparison operator -> phrases that state the opposite boundary (reject when SQL has the op on a
# numeric or date literal).
OPPOSITE_BOUNDARY_WORDS: dict[str, tuple[str, ...]] = {
    ">=": ("above", "over", "more than"),
    ">": ("at least",),
    "<=": ("below", "under", "less than"),
    "<": ("at most",),
}
_COMPARISONS: dict[type[exp.Expression], str] = {
    exp.GTE: ">=",
    exp.GT: ">",
    exp.LTE: "<=",
    exp.LT: "<",
}

MONTHS = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)
_ONES = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen"
).split()
_TENS = {2: "twenty", 3: "thirty", 4: "forty", 5: "fifty", 6: "sixty", 7: "seventy", 8: "eighty"}
_TENS[9] = "ninety"

SQL_KEYWORDS = re.compile(r"\b(SELECT|FROM|JOIN|WHERE|HAVING)\b")
SQL_PHRASES = re.compile(r"\bgroup\s+by\b|\border\s+by\b", re.IGNORECASE)
SNAKE_CASE = re.compile(r"\b(?=[A-Za-z0-9_]*[a-z])[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+\b")
NUMBER = re.compile(r"\d+(?:\.\d+)?")
MOJIBAKE = re.compile("Ã|Â|â€|�")
TOKEN = re.compile(r"[a-z0-9]+")
ISO_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")

Row = dict[str, Any]


def clean(question: Any) -> str:
    """Normalise one question: whitespace, markdown, bullets/numbering, wrapping quotes."""
    text = str(question or "").replace("\r", " ").replace("\n", " ")
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"^(?:[-*•]+|\d+[.)])\s+", "", text)
    text = re.sub(r"^question\s*\d*\s*:\s*", "", text, flags=re.IGNORECASE)
    text = text.replace("**", "").replace("`", "").replace("*", "")
    text = re.sub(r"^#+\s*", "", text)
    text = text.strip().strip("\"'“”‘’").strip()
    return re.sub(r"\s+", " ", text)


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    """Whole-word, case-insensitive match allowing a plural 's'."""
    words = r"\s+".join(re.escape(w) for w in phrase.lower().split())
    return re.compile(rf"(?<![a-z0-9]){words}s?(?![a-z0-9])", re.IGNORECASE)


def load_pii_phrases(path: Path = DICTIONARY_PATH) -> list[str]:
    """PII phrases: explicit PII_WORDS plus dictionary pii column names with 2+ words.

    A one-word column phrase ('email') is left out: it is also a normal word in question text.
    """
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    phrases: set[str] = set(PII_WORDS)
    for table in (data.get("tables") or {}).values():
        for column, spec in ((table or {}).get("columns") or {}).items():
            if isinstance(spec, dict) and spec.get("pii") is True:
                phrase = column.replace("_", " ").lower()
                if len(phrase.split()) >= 2:
                    phrases.add(phrase)
    return sorted(phrases)


def load_golden_questions(root: Path = REPO) -> list[str]:
    """Every question in data/eval/golden/*.yaml and data/eval/unanswerable.yaml."""
    paths = sorted((root / "data" / "eval" / "golden").glob("*.yaml"))
    paths.append(root / "data" / "eval" / "unanswerable.yaml")
    questions: list[str] = []
    for path in paths:
        if not path.exists():
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for item in data.get("items") or []:
            if isinstance(item, dict) and isinstance(item.get("question"), str):
                questions.append(item["question"])
    return questions


# --- fact coverage -----------------------------------------------------------------------


def _norm(text: str) -> str:
    """Lowercase, with hyphens and underscores read as spaces ('past_due' ~ 'past due')."""
    return " ".join(re.sub(r"[-_]", " ", text.lower()).split())


def _has_words(needle: str, hay: str) -> bool:
    """Needle appears in hay with no letter or digit touching either side."""
    return re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", hay) is not None


def _number_words(n: int) -> list[str]:
    if n < 20:
        return [_ONES[n]]
    if n < 100:
        tens, ones = divmod(n, 10)
        word = _TENS[tens]
        return [word] if ones == 0 else [f"{word} {_ONES[ones]}"]
    if n == 100:
        return ["one hundred", "hundred"]
    return []


def _as_number(value: str) -> float | None:
    try:
        return float(value)
    except ValueError:
        return None


def _is_date(value: str) -> bool:
    return ISO_DATE.match(value) is not None


def _number_present(value: str, question: str) -> bool:
    """'5' is covered by '5', '5.0'-style decimals as written, or 'five' (small numbers)."""
    num = _as_number(value)
    if num is None:
        return False
    if num.is_integer():
        n = int(num)
        forms = [str(n), f"{n:,}"]
        if 0 <= n <= 100:
            forms += _number_words(n)
    else:
        forms = [f"{num:g}", value]
    return any(_has_words(form.lower(), question) for form in forms)


def _date_present(value: str, question: str) -> bool:
    """An ISO date is covered by its digits or by the spelled-out month name."""
    match = ISO_DATE.match(value)
    if match is None:
        return False
    year, month, day = match.groups()
    digits = f"{year} {month} {day}"
    return _has_words(digits, question) or _has_words(MONTHS[int(month) - 1], question)


def _string_present(value: str, question: str) -> bool:
    core = " ".join(re.sub(r"[^a-z0-9]+", " ", _norm(value)).split())
    if not core:
        return True  # nothing to match (e.g. a pure LIKE wildcard)
    hay = " ".join(re.sub(r"[^a-z0-9]+", " ", _norm(question)).split())
    return _has_words(core, hay)


def _value_present(value: str, question: str) -> bool:
    """True when a fact value (number, ISO date or text) is stated in the question."""
    value = str(value).strip()
    if _as_number(value) is not None:
        return _number_present(value, _norm(question))
    if _is_date(value):
        return _date_present(value, _norm(question))
    return _string_present(value, question)


@functools.lru_cache(maxsize=4096)
def _parse(sql: str) -> exp.Expression | None:
    try:
        return sqlglot.parse_one(sql)  # generic dialect
    except Exception:  # unparseable SQL: the gates below have nothing to check
        return None


@functools.lru_cache(maxsize=4096)
def sql_filter_literals(sql: str) -> tuple[tuple[str, str], ...]:
    """(kind, value) for every literal inside WHERE, HAVING and LIMIT, in SQL order.

    kind is 'number', 'date' (ISO-looking string) or 'string'.
    """
    tree = _parse(sql)
    if tree is None:
        return ()
    found: dict[tuple[str, str], None] = {}
    for clause in tree.find_all(exp.Where, exp.Having, exp.Limit):
        # 'SELECT 1' inside EXISTS is a projection, not a filter value: skip projected literals.
        projected = {
            id(lit)
            for select in clause.find_all(exp.Select)
            for proj in select.expressions
            for lit in proj.find_all(exp.Literal)
        }
        for lit in clause.find_all(exp.Literal):
            if id(lit) in projected:
                continue
            value = str(lit.this)
            if not lit.is_string:
                found[("number", value)] = None
            elif _is_date(value):
                found[("date", value)] = None
            else:
                found[("string", value)] = None
    return tuple(found)


@functools.lru_cache(maxsize=4096)
def sql_boundary_ops(sql: str) -> frozenset[str]:
    """Comparison operators (>=, >, <=, <) that have a numeric or date literal on one side."""
    tree = _parse(sql)
    if tree is None:
        return frozenset()
    ops: set[str] = set()
    for node in tree.find_all(*_COMPARISONS):
        for side in (node.left, node.right):
            if isinstance(side, exp.Literal) and (not side.is_string or _is_date(str(side.this))):
                ops.add(_COMPARISONS[type(node)])
    return frozenset(ops)


def _gated_facts(facts: Any) -> list[str]:
    """Values of the row's literal/limit facts (the ones that must appear in the question)."""
    if not isinstance(facts, list):
        return []
    return [
        str(f["value"])
        for f in facts
        if isinstance(f, dict)
        and f.get("kind") in ("literal", "limit")
        and f.get("value") is not None
    ]


def fact_reject(question: str, sql: str, facts: Any = None) -> str | None:
    """'missing_fact' if a WHERE/HAVING/LIMIT value, or a gated row fact, is not in the question."""
    for _kind, value in sql_filter_literals(sql):
        if not _value_present(value, question):
            return "missing_fact"
    for value in _gated_facts(facts):
        if not _value_present(value, question):
            return "missing_fact"
    return None


def boundary_reject(question: str, sql: str) -> str | None:
    """'boundary_word' if the SQL compares a numeric/date literal with >=, >, <= or < and the
    question uses the opposite phrase ('above' for >=, 'at least' for >, and so on)."""
    low = question.lower()
    for op in sorted(sql_boundary_ops(sql)):
        for phrase in OPPOSITE_BOUNDARY_WORDS[op]:
            if _phrase_pattern(phrase).search(low):
                return "boundary_word"
    return None


def count_facts(question: str, sql: str, facts: Any = None) -> int:
    """How many SQL literals and row facts the question states (consistency tie-break)."""
    n = sum(1 for _kind, value in sql_filter_literals(sql) if _value_present(value, question))
    if not isinstance(facts, list):
        return n
    values = [str(f["value"]) for f in facts if isinstance(f, dict) and f.get("value") is not None]
    return n + sum(1 for value in values if _value_present(value, question))


def hard_reject(
    question: str,
    sql: str,
    tables: Sequence[str],
    pii: Iterable[str],
    raw: str | None = None,
    facts: Any = None,
    template_question: str | None = None,
) -> str | None:
    """Return the reason a cleaned question must be dropped, or None if it passes.

    `raw` is the question before clean() (clean strips backticks, so quoted table names are
    checked on it). Plain English nouns that happen to be table names (orders, users) pass.
    `pii` phrases of one word are ignored (see load_pii_phrases). `facts` is the row's optional
    facts list. `template_question` is the template question the paraphrase came from; the
    deterministic gates in training/data_gen/gates.py use it (reasons 'definition:*', 'value:*',
    'window:*', 'negation:*', 'aggregate:*').
    """
    words = question.split()
    if not question:
        return "empty"
    if len(words) < MIN_WORDS:
        return "too_short"
    if len(words) > MAX_WORDS:
        return "too_long"
    if MOJIBAKE.search(question):
        return "mojibake"
    if SQL_KEYWORDS.search(question) or SQL_PHRASES.search(question):
        return "sql_keyword"
    if snake_leaks(question, sql):
        return "snake_case"
    text = question if raw is None else raw
    for table in tables:
        name = re.escape(table)
        verbatim = "_" in table and re.search(
            rf"(?<![A-Za-z0-9_]){name}(?![A-Za-z0-9_])", question, re.IGNORECASE
        )
        quoted = re.search(rf"[`\"]{name}[`\"]", text, re.IGNORECASE)
        if verbatim or quoted:
            return "raw_table_name"
    sql_numbers = {float(n) for n in NUMBER.findall(sql)}
    if any(float(n) not in sql_numbers for n in NUMBER.findall(question)):
        return "number_not_in_sql"
    personal = [p for p in pii if len(p.split()) >= 2]
    for phrase in [*personal, *PII_WORDS]:
        if _phrase_pattern(phrase).search(question):
            return "pii_phrase"
    if fact_reject(question, sql, facts) is not None:
        return "missing_fact"
    if boundary_reject(question, sql) is not None:
        return "boundary_word"
    return gate_reject(question, sql, template_question=template_question)


class GoldenGuard:
    """Flags questions too close to any golden or unanswerable question."""

    def __init__(self, questions: Iterable[str], ratio: float = GOLDEN_RATIO) -> None:
        self._items = [(q.lower(), set(TOKEN.findall(q.lower()))) for q in questions]
        self._ratio = ratio

    def hits(self, question: str) -> bool:
        low = question.lower()
        tokens = set(TOKEN.findall(low))
        for other, other_tokens in self._items:
            union = len(tokens | other_tokens)
            if not union or len(tokens & other_tokens) / union < GOLDEN_JACCARD:
                continue
            if difflib.SequenceMatcher(None, low, other).ratio() > self._ratio:
                return True
        return False


def _char_grams(text: str) -> Counter[str]:
    padded = f" {text.lower()} "
    grams: Counter[str] = Counter()
    for n in (3, 4, 5):
        for i in range(len(padded) - n + 1):
            grams[padded[i : i + n]] += 1
    return grams


def tfidf_vectors(texts: Sequence[str]) -> list[dict[str, float]]:
    """Char 3-5gram TF-IDF vectors, L2-normalised. IDF is computed over `texts`."""
    counts = [_char_grams(t) for t in texts]
    df: Counter[str] = Counter()
    for c in counts:
        df.update(c.keys())
    n = len(texts)
    vectors: list[dict[str, float]] = []
    for c in counts:
        vec = {g: tf * (math.log((n + 1) / (df[g] + 1)) + 1.0) for g, tf in c.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        vectors.append({g: v / norm for g, v in vec.items()})
    return vectors


def cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(v * b.get(g, 0.0) for g, v in a.items())


@dataclass
class _Cand:
    row: int
    pos: int
    style: str
    question: str
    score: float = 0.0
    facts: int = 0


def _rank_group(group: list[_Cand], vectors: dict[int, dict[str, float]]) -> None:
    """Set each candidate's score to its mean cosine to the other candidates of its SQL."""
    for c in group:
        others = [o for o in group if o is not c]
        c.score = (
            sum(cosine(vectors[id(c)], vectors[id(o)]) for o in others) / len(others)
            if others
            else 0.0
        )


def select_questions(
    rows: Sequence[Row],
    per_sql: int = 2,
    skeleton_cap: int = DEFAULT_SKELETON_CAP,
    golden_questions: Iterable[str] | None = None,
    pii_phrases: Iterable[str] | None = None,
    rejected: list[tuple[str, str]] | None = None,
) -> tuple[list[Row], dict[str, Any]]:
    """Filter and select verbalized questions. Returns (kept_rows, stats).

    `golden_questions` and `pii_phrases` default to the repo's golden/unanswerable files and
    the saas dictionary; pass lists in tests. If `rejected` is a list, every dropped question is
    appended to it as (reason, question), for the --report sample view.
    Stats: rows_in, candidates_in, rows_out, candidates_out, reasons (dropped candidates per
    reason, sorted by name).
    """
    if per_sql < 1 or skeleton_cap < 1:
        raise ValueError("per_sql and skeleton_cap must be >= 1")
    guard = GoldenGuard(load_golden_questions() if golden_questions is None else golden_questions)
    pii = load_pii_phrases() if pii_phrases is None else list(pii_phrases)
    reasons: Counter[str] = Counter()
    candidates_in = 0
    groups: dict[str, list[_Cand]] = {}

    def _drop(reason: str, question: str) -> None:
        reasons[reason] += 1
        if rejected is not None:
            rejected.append((reason, question))

    for row_index, row in enumerate(rows):
        sql = str(row.get("sql") or "").strip()
        cands = row.get("candidates")
        tables = [str(t) for t in (row.get("tables") or [])]
        facts = row.get("facts")
        if not sql or not isinstance(cands, list):
            reasons["bad_row"] += 1
            candidates_in += len(cands) if isinstance(cands, list) else 0
            continue
        for pos, cand in enumerate(cands):
            candidates_in += 1
            cand = cand if isinstance(cand, dict) else {}
            style = str(cand.get("style") or "unknown").strip().lower()
            question = clean(cand.get("question"))
            raw = str(cand.get("question") or "")
            reason = hard_reject(
                question,
                sql,
                tables,
                pii,
                raw=raw,
                facts=facts,
                template_question=row.get("template_question"),
            )
            if reason is None and guard.hits(question):
                reason = "golden_overlap"
            if reason is not None:
                _drop(reason, question)
                continue
            item = _Cand(row_index, pos, style, question)
            item.facts = count_facts(question, sql, facts)
            groups.setdefault(sql, []).append(item)

    survivors = [c for group in groups.values() for c in group]
    texts = [c.question for c in survivors]
    vectors_flat = tfidf_vectors(texts)
    vectors = {id(c): v for c, v in zip(survivors, vectors_flat, strict=True)}

    chosen_all: list[_Cand] = []
    for group in groups.values():
        _rank_group(group, vectors)
        # Scores within 0.005 count as equal; among equals, the candidate stating more facts wins.
        ranked = sorted(group, key=lambda c: (-round(c.score, 2), -c.facts, c.question))
        chosen: list[_Cand] = []
        styles: set[str] = set()
        for cand in ranked:
            if len(chosen) >= per_sql:
                _drop("per_sql_cap", cand.question)
            elif cand.style in styles:
                _drop("style_repeat", cand.question)
            elif any(
                difflib.SequenceMatcher(None, cand.question.lower(), k.question.lower()).ratio()
                > DUPLICATE_RATIO
                for k in chosen
            ):
                _drop("near_duplicate", cand.question)
            else:
                chosen.append(cand)
                styles.add(cand.style)
        chosen_all.extend(chosen)

    shape_count: Counter[str] = Counter()
    shape_cache: dict[str, str] = {}
    kept: list[_Cand] = []
    for cand in sorted(chosen_all, key=lambda c: (c.row, c.pos)):
        sql = rows[cand.row]["sql"].strip()
        if sql not in shape_cache:
            try:
                shape_cache[sql] = sql_shape(sql)
            except Exception:  # unparseable SQL: fall back to whitespace-normalised text
                shape_cache[sql] = " ".join(sql.lower().split())
        shape = shape_cache[sql]
        if shape_count[shape] >= skeleton_cap:
            _drop("skeleton_cap", cand.question)
            continue
        shape_count[shape] += 1
        kept.append(cand)

    by_row: dict[int, list[_Cand]] = {}
    for cand in kept:
        by_row.setdefault(cand.row, []).append(cand)
    kept_rows: list[Row] = []
    for row_index in sorted(by_row):
        picks = sorted(by_row[row_index], key=lambda c: c.pos)
        kept_rows.append(
            {
                **rows[row_index],
                "candidates": [{"style": c.style, "question": c.question} for c in picks],
            }
        )

    stats = {
        "rows_in": len(rows),
        "candidates_in": candidates_in,
        "rows_out": len(kept_rows),
        "candidates_out": len(kept),
        "reasons": dict(sorted(reasons.items())),
    }
    return kept_rows, stats


def _read_jsonl(path: Path) -> list[Row]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def format_report(
    stats: dict[str, Any],
    rejected: Sequence[tuple[str, str]],
    top: int | None = None,
    samples: int = 5,
) -> str:
    """Reject counts for every reason, then up to `samples` dropped questions per reason.

    `top` limits how many reasons (largest first) get a sample block; None means all.
    """
    counts = stats["reasons"]
    ranked = sorted(counts, key=lambda r: (-counts[r], r))
    lines = [f"dropped candidates: {sum(counts.values())} of {stats['candidates_in']} in"]
    lines.extend(f"  {reason}: {counts[reason]}" for reason in ranked)
    for reason in ranked if top is None else ranked[:top]:
        examples = [q for r, q in rejected if r == reason][:samples]
        if examples:
            lines.append(f"\n[{reason}] sample questions:")
            lines.extend(f"  - {q}" for q in examples)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--in", dest="src", type=Path, required=True)
    parser.add_argument("--out", dest="dst", type=Path, required=True)
    parser.add_argument("--per-sql", type=int, default=2)
    parser.add_argument("--skeleton-cap", type=int, default=DEFAULT_SKELETON_CAP)
    parser.add_argument(
        "--report",
        action="store_true",
        help="also print reject counts per reason and up to 5 sample dropped questions per reason",
    )
    args = parser.parse_args(argv)

    rows = _read_jsonl(args.src)
    rejected: list[tuple[str, str]] = []
    kept, stats = select_questions(
        rows, per_sql=args.per_sql, skeleton_cap=args.skeleton_cap, rejected=rejected
    )
    args.dst.parent.mkdir(parents=True, exist_ok=True)
    with args.dst.open("w", encoding="utf-8", newline="\n") as fh:
        for row in kept:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(json.dumps(stats, indent=2, ensure_ascii=False))
    if args.report:
        print()
        print(format_report(stats, rejected))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
