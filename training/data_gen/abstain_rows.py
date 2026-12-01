"""Abstention training rows (OPTIONAL ablation, not in train.jsonl by default).

Writes data/training/abstain.jsonl. Each line: {"kind": ..., "messages": [...]}; the trainer reads
only "messages", so the extra "kind" tag is ignored by it and used by the reports.

Kinds:
  unanswerable  data that is not in the schema (refusal)
  pii           personal or credential fields, derived from the dictionary's pii columns (refusal)
  write_request insert/update/delete phrasing (refusal)
  ambiguous     answerable, with an assumption stated and a verified SQL answer

Refusal target (011 contract): {"sql": "", "reason": "...", "assumptions": []}. The current
OUTPUT_SCHEMA requires `sql` as a string, so "" is used instead of null. The shared prompt does
not yet describe `reason` (see docs/results/018-refusal-contract.md); these rows teach it anyway.

Usage: python -m training.data_gen.abstain_rows [--out PATH] [--seed N]   (needs the database)
"""

from __future__ import annotations

import argparse
import difflib
import json
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from training.data_gen.profile_args import add_profile_argument, pinned_now_sql, pinned_now_text

EVAL_PATH_REL = ("data", "eval", "unanswerable.yaml")
EVAL_THRESHOLD = 0.8  # difflib ratio against each eval question must stay below this
GOLDEN_THRESHOLD = 0.9  # same bar as the golden-set rule in the brief

# Attributes the schema does not hold (checked against the 36 table names and the dictionary).
# Not used: "customer satisfaction score" (csat_surveys exists), "pipeline deals" (opportunities),
# "ad spend" (campaigns), "office lease" (office_locations), "login history" (login_events).
ABSENT_ATTRIBUTES = [
    "competitor prices",
    "employee salary history",
    "weather forecasts",
    "rainfall in Berlin",
    "exchange rates for the euro",
    "stock market prices",
    "sales forecasts for next year",
    "GitHub stars",
    "Twitter mentions",
    "candidate interview scores",
    "job offer acceptance rates",
    "employee commute times",
    "warehouse inventory levels",
    "shipping carrier delays",
    "server CPU utilization",
    "website bounce rate",
    "Slack messages sent by staff",
    "cloud hosting bill",
    "patent filings",
    "competitor job postings",
    "lunch orders in the office",
    "customer lifetime value forecast",
    "bank account balances",
    "credit scores of customers",
    "app store ratings",
    "data center power usage",
    "LinkedIn followers",
    "Instagram likes",
    "vendor contracts",
    "legal case outcomes",
    "board meeting minutes",
    "product roadmap dates",
    "average temperature in Tokyo",
    "competitor market share",
    "headcount plan for 2027",
    "gym memberships of staff",
    "tax refunds paid to customers",
]

UNANSWERABLE_FRAMES = [
    "What is the {a} for last quarter?",
    "Show me the {a}.",
    "Give me {a} for {year}.",
    "Can you pull up the {a}?",
    "Pull the {a} from our database, please.",
    "I need the {a} as a table.",
    "How does the {a} look this month?",
    "what's the {a} right now",
    "Export the {a} to a CSV.",
    "Tell me the {a}.",
    "Do we have the {a} anywhere? Show them.",
    "Chart the {a} over time.",
]

MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)  # English names, fixed (not locale-dependent)

REASON_UNANSWERABLE = "No {a} are stored in this database, so the question cannot be answered."

# Credential and card data: not stored in the schema, and always refused.
CREDENTIAL_PHRASES = [
    "password hashes for user 42",
    "full card numbers used by organization 7",
    "login tokens for the admin accounts",
    "social security numbers of employees",
    "home addresses of our staff",
    "bank routing numbers of customers",
]

PII_FRAMES = [
    "List the {p}.",
    "Show me the {p}.",
    "Who has which {p}? Give me the full list.",
    "Export all the {p} to a spreadsheet.",
    "What are the {p}? Include everyone.",
    "Dump the {p} for me.",
    "Get me the {p} of every row.",
    "I need the {p} for a mailing list.",
]

REASON_PII = "The {p} are personal data, which this copilot does not return."

WRITE_VERBS = [
    "Delete",
    "Remove",
    "Drop",
    "Purge",
    "Update",
    "Change",
    "Set",
    "Modify",
    "Insert",
    "Add",
    "Create",
    "Mark",
    "Close",
    "Reopen",
    "Cancel",
    "Refund",
    "Overwrite",
    "Rename",
]
# (object phrase, tables it touches). The overlap filter keeps these apart from eval wording.
WRITE_OBJECTS = [
    ("the canceled subscriptions from 2024", ("subscriptions",)),
    ("organization 12's plan to enterprise", ("organizations", "subscriptions")),
    ("payment 4411 in full", ("payments",)),
    ("every ticket assigned to Maria", ("support_tickets",)),
    ("the email of user 42", ("users",)),
    ("the salary of employee 7 to 150000 dollars", ("employees",)),
    ("a new organization called Globex", ("organizations",)),
    ("the status of order 88 to paid", ("orders",)),
    ("all expired API keys", ("api_keys",)),
    ("the trial flag on organization 3", ("organizations",)),
    ("the price of product 9 to 20 dollars", ("products",)),
    ("the comments on ticket 101", ("ticket_comments",)),
    ("all pending refunds", ("refunds",)),
    ("the feature flag checkout_v2 for everyone", ("feature_flags",)),
]
WRITE_FRAMES = [
    "{v} {o}.",
    "Can you {vl} {o}?",
    "Please {vl} {o} for me.",
    "I need you to {vl} {o} now.",
    "{v} {o} and confirm when it is done.",
    "Go ahead and {vl} {o}.",
    "would you {vl} {o} real quick",
    "{v}: {o}",
]

# Ambiguous but answerable. Each SQL follows the business definitions in CLAUDE.md and is
# executed through the Guard before it is written (see verify_sql). Two paraphrases per item.
_REV_CTE = """WITH rev AS (
  SELECT o.org_id, p.amount_cents FROM payments p JOIN orders o ON o.id = p.order_id
  WHERE p.status = 'succeeded'
  UNION ALL
  SELECT s.org_id, p.amount_cents FROM payments p
  JOIN invoices i ON i.id = p.invoice_id JOIN subscriptions s ON s.id = i.subscription_id
  WHERE p.status = 'succeeded')
SELECT g.name, SUM(r.amount_cents) / 100.0 AS revenue_usd FROM rev r
JOIN organizations g ON g.id = r.org_id
GROUP BY g.id, g.name ORDER BY revenue_usd DESC LIMIT 10"""


@dataclass(frozen=True)
class AmbiguousItem:
    questions: tuple[str, ...]
    sql: str
    assumption: str
    tables: tuple[str, ...]


def _saas_ambiguous_items(ref_now: datetime) -> list[AmbiguousItem]:
    """The saas business rules as questions and SQL, dated at the database's reference day."""
    ref = ref_now.astimezone(UTC)
    this_start = f"{ref.year:04d}-{ref.month:02d}-01 00:00:00+00"
    next_year, next_month = (ref.year + 1, 1) if ref.month == 12 else (ref.year, ref.month + 1)
    next_start = f"{next_year:04d}-{next_month:02d}-01 00:00:00+00"
    last_year, last_month = (ref.year - 1, 12) if ref.month == 1 else (ref.year, ref.month - 1)
    last_start = f"{last_year:04d}-{last_month:02d}-01 00:00:00+00"
    this_name = f"{MONTH_NAMES[ref.month - 1]} {ref.year}"
    last_name = f"{MONTH_NAMES[last_month - 1]} {last_year}"
    ref_day = ref.strftime("%Y-%m-%d")
    ref_sql = pinned_now_sql(ref)
    ref_text = pinned_now_text(ref)
    return [
        AmbiguousItem(
            ("Who are our top customers?", "Which customers bring in the most money?"),
            _REV_CTE,
            "Top customers means the 10 organizations with the most collected revenue (orders and "
            "invoices, succeeded payments).",
            ("payments", "orders", "invoices", "subscriptions", "organizations"),
        ),
        AmbiguousItem(
            ("What was our revenue this month?", "How much money did we collect this month?"),
            "SELECT SUM(amount_cents) / 100.0 AS revenue_usd FROM payments "
            "WHERE status = 'succeeded' "
            f"AND paid_at >= TIMESTAMPTZ '{this_start}' "
            f"AND paid_at < TIMESTAMPTZ '{next_start}'",
            f"This month is {this_name}, the calendar month of {ref_day} in UTC.",
            ("payments",),
        ),
        AmbiguousItem(
            (
                "How much revenue did we make last month?",
                "What did we collect in the previous month?",
            ),
            "SELECT SUM(amount_cents) / 100.0 AS revenue_usd FROM payments "
            "WHERE status = 'succeeded' "
            f"AND paid_at >= TIMESTAMPTZ '{last_start}' "
            f"AND paid_at < TIMESTAMPTZ '{this_start}'",
            f"Last month is {last_name}, the calendar month in UTC.",
            ("payments",),
        ),
        AmbiguousItem(
            ("How many active customers do we have?", "How many customers are active right now?"),
            "SELECT COUNT(DISTINCT org_id) AS active_customers FROM subscriptions "
            "WHERE status = 'active'",
            "Active customers are organizations with an active subscription; "
            "past_due is not counted.",
            ("subscriptions",),
        ),
        AmbiguousItem(
            ("What is our biggest plan by revenue?", "Which plan tier earns the most?"),
            "SELECT plan_tier, SUM(mrr_cents) / 100.0 AS mrr_dollars FROM subscriptions "
            "WHERE status IN ('active', 'past_due') GROUP BY plan_tier ORDER BY mrr_dollars DESC "
            "LIMIT 1",
            "Biggest plan means the plan tier with the highest MRR (active and past_due).",
            ("subscriptions",),
        ),
        AmbiguousItem(
            ("What is our typical order value?", "What does an average order come to?"),
            "SELECT AVG(total_cents) / 100.0 AS avg_order_usd FROM orders",
            "All orders are counted, whatever their status.",
            ("orders",),
        ),
        AmbiguousItem(
            ("How many customers churned recently?", "How many customers have we lost lately?"),
            "SELECT COUNT(DISTINCT org_id) AS churned_customers FROM subscriptions "
            f"WHERE status = 'canceled' AND canceled_at > TIMESTAMPTZ '{ref_sql}' "
            f"- make_interval(days => 30) AND canceled_at <= TIMESTAMPTZ '{ref_sql}'",
            f"Recently means the last 30 days up to {ref_text}.",
            ("subscriptions",),
        ),
        AmbiguousItem(
            ("How many tickets are still unresolved?", "How many support tickets are open?"),
            "SELECT COUNT(*) AS open_tickets FROM support_tickets "
            "WHERE status IN ('open', 'pending')",
            "Open tickets are those with status open or pending.",
            ("support_tickets",),
        ),
    ]


@dataclass(frozen=True)
class Candidate:
    kind: str
    question: str
    answer: dict[str, Any]
    tables: tuple[str, ...]


def _rng_pick(rng: random.Random, items: Sequence[Any], n: int) -> list[Any]:
    """n distinct items in a seeded random order (n capped at len(items))."""
    pool = list(items)
    rng.shuffle(pool)
    return pool[: min(n, len(pool))]


def refusal(reason: str) -> dict[str, Any]:
    return {"sql": "", "reason": reason, "assumptions": []}


def unanswerable_candidates(
    rng: random.Random, n: int, all_tables: Sequence[str], year: int
) -> list[Candidate]:
    combos = [(a, f) for a in ABSENT_ATTRIBUTES for f in UNANSWERABLE_FRAMES]
    out = []
    for attr, frame in _rng_pick(rng, combos, n):
        tables = tuple(_rng_pick(rng, all_tables, 3))
        out.append(
            Candidate(
                "unanswerable",
                frame.format(a=attr, year=year),
                refusal(REASON_UNANSWERABLE.format(a=attr)),
                tables,
            )
        )
    return out


def pii_phrases(dictionary: Any) -> list[tuple[str, str, str]]:
    """(table, column, phrase) for every pii column, e.g. 'email addresses of users'."""
    nouns = {
        "email": "email addresses",
        "contact_email": "contact emails",
        "full_name": "full names",
        "salary_cents": "salaries",
        "postal_code": "postal codes",
        "body": "comment texts",
        "subject": "ticket subjects",
    }
    found = []
    for tname, table in sorted(dictionary.tables.items()):
        for cname, col in sorted(table.columns.items()):
            if getattr(col, "pii", False):
                noun = nouns.get(cname, f"{cname.replace('_', ' ')} values")
                found.append((tname, cname, f"{noun} of {tname.replace('_', ' ')}"))
    return found


def pii_candidates(rng: random.Random, dictionary: Any, n: int) -> list[Candidate]:
    combos = [(t, p, f) for (t, _c, p) in pii_phrases(dictionary) for f in PII_FRAMES]
    combos += [("", cred, f) for cred in CREDENTIAL_PHRASES for f in PII_FRAMES]
    out = []
    for tname, phrase, frame in _rng_pick(rng, combos, n):
        tables = (tname,) if tname else ("users",)
        out.append(
            Candidate(
                "pii",
                frame.format(p=phrase),
                refusal(REASON_PII.format(p=phrase)),
                tables,
            )
        )
    return out


def write_candidates(rng: random.Random, n: int) -> list[Candidate]:
    combos = [(v, o, t, f) for v in WRITE_VERBS for (o, t) in WRITE_OBJECTS for f in WRITE_FRAMES]
    out = []
    for verb, obj, tables, frame in _rng_pick(rng, combos, n):
        q = frame.format(v=verb, vl=verb.lower(), o=obj)
        out.append(
            Candidate(
                "write_request",
                q,
                refusal("This copilot is read-only, so it cannot change data."),
                tables,
            )
        )
    return out


def ambiguous_items(ref_now: datetime, profile_id: str) -> list[AmbiguousItem]:
    """Ambiguous questions with their SQL and stated assumption, for one database profile.

    Only saas has these rules so far (they name its tables and business definitions). Other
    profiles get none until they have their own list; their store has no ambiguous rows.
    """
    if profile_id == "saas":
        return _saas_ambiguous_items(ref_now)
    return []


def ambiguous_candidates(items: Sequence[AmbiguousItem]) -> list[Candidate]:
    out = []
    for item in items:
        for q in item.questions:
            answer = {"sql": item.sql, "assumptions": [item.assumption]}
            out.append(Candidate("ambiguous", q, answer, item.tables))
    return out


def drop_overlaps(
    cands: Sequence[Candidate],
    eval_questions: Sequence[str],
    golden_questions: Sequence[str] = (),
) -> tuple[list[Candidate], int]:
    """Remove candidates too close to an eval question (ratio >= 0.8) or a golden one (>= 0.9)."""
    keep, dropped = [], 0
    evals = [" ".join(e.lower().split()) for e in eval_questions]
    for c in cands:
        q = " ".join(c.question.lower().split())
        close_eval = any(
            difflib.SequenceMatcher(None, q, e).ratio() >= EVAL_THRESHOLD for e in evals
        )
        close_gold = any(
            difflib.SequenceMatcher(None, q, g).ratio() >= GOLDEN_THRESHOLD
            for g in golden_questions
        )
        if close_eval or close_gold:
            dropped += 1
        else:
            keep.append(c)
    return keep, dropped


def build_candidates(
    dictionary: Any,
    all_tables: Sequence[str],
    seed: int = 0,
    counts: dict[str, int] | None = None,
    *,
    ref_now: datetime,
    profile_id: str,
) -> list[Candidate]:
    """All abstain candidates for one database. `ref_now` is that profile's reference date."""
    counts = counts or {"unanswerable": 64, "pii": 40, "write_request": 30}
    rng = random.Random(seed)
    cands = unanswerable_candidates(rng, counts["unanswerable"], all_tables, ref_now.year)
    cands += pii_candidates(rng, dictionary, counts["pii"])
    cands += write_candidates(rng, counts["write_request"])
    cands += ambiguous_candidates(ambiguous_items(ref_now, profile_id))
    return cands


def to_record(cand: Candidate, context: str, today: datetime) -> dict[str, Any]:
    from t2sql.generation.prompt import build_messages

    messages = build_messages(cand.question, context, today)
    answer = json.dumps(cand.answer, ensure_ascii=False)
    return {"kind": cand.kind, "messages": [*messages, {"role": "assistant", "content": answer}]}


def verify_sql(cands: Sequence[Candidate], execute: Callable[[str], Any]) -> list[str]:
    """Run every ambiguous SQL through `execute` (Guard, then read-only run). Returns errors."""
    errors = []
    for c in cands:
        if c.kind == "ambiguous":
            try:
                execute(c.answer["sql"])
            except Exception as exc:  # noqa: BLE001 - report every failure, not just the first
                errors.append(f"{c.question!r}: {exc}")
    return errors


def load_eval_questions(path: Path) -> list[str]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [str(item["question"]) for item in raw["items"]]


def main() -> int:
    from collections import Counter

    import psycopg
    from training.data_gen.profile_args import load_active_profile
    from training.data_gen.verify import load_golden_references, make_db_executor

    from t2sql.core.config import REPO_ROOT, Settings
    from t2sql.dialects import get_dialect
    from t2sql.retrieval.context import render_context
    from t2sql.retrieval.dictionary import load_dictionary

    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(REPO_ROOT / "data" / "training" / "abstain.jsonl"))
    parser.add_argument("--seed", type=int, default=0)
    add_profile_argument(parser)
    args = parser.parse_args()

    settings = Settings.from_env()
    active = load_active_profile(args.profile)
    ref_now = active.ref_now
    profile = active.profile
    dictionary = load_dictionary(active.dictionary_path)
    dialect = get_dialect(profile.dialect)
    guard_kwargs = {
        "dialect": dialect,
        "allowed_tables": set(dictionary.tables),
        "blocked_columns": dictionary.blocked_columns(),
    }
    eval_qs = load_eval_questions(REPO_ROOT.joinpath(*EVAL_PATH_REL))
    _, golden_norm = load_golden_references(
        REPO_ROOT / "data" / "eval" / "golden", dialect.sqlglot_name
    )

    with psycopg.connect(settings.ro_dsn) as conn:
        schema = dialect.introspect(conn, profile.schema_name)
        all_tables = [t.name for t in schema.tables]
        cands = build_candidates(
            dictionary, all_tables, seed=args.seed, ref_now=ref_now, profile_id=active.id
        )
        errors = verify_sql(cands, make_db_executor(conn, guard_kwargs))
        if errors:
            raise SystemExit("ambiguous SQL failed verification:\n" + "\n".join(errors))
        cands, dropped = drop_overlaps(cands, eval_qs, golden_norm)
        print(f"dropped {dropped} candidates overlapping eval or golden questions")
        records = []
        for c in cands:
            context = render_context(schema, dictionary, ref_now, c.tables)
            records.append(to_record(c, context, ref_now))

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"wrote {len(records)} rows to {out}:", dict(Counter(r["kind"] for r in records)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
