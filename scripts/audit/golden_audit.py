"""Read-only audit of the golden set (data/eval/golden/*.yaml). Prints a report, writes nothing.

Usage (venv active, database running):
    python scripts/audit/golden_audit.py > <scratch file>
Every golden SQL runs through guard_sql then run_guarded (read-only role). Schema metadata comes
from the dialect's own introspection (catalog only, never row data). Lines marked "heuristic" are
pointers for a human to read, not verdicts.
"""

import argparse
import collections
import difflib
import itertools
import re
import sys
from datetime import UTC, datetime

import psycopg
import sqlglot
from sqlglot import exp

from t2sql.core.config import REPO_ROOT, Settings
from t2sql.core.metric_render import render_metric_sql
from t2sql.core.profile import load_profile
from t2sql.core.result_compare import results_match
from t2sql.dialects import get_dialect
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.validation.executor import QueryTimeout, run_guarded
from t2sql.validation.golden import GoldenItem, load_all_golden, load_golden_file
from t2sql.validation.guard import GuardViolation, guard_sql
from t2sql.validation.splits import split_of

GOLDEN_DIR = REPO_ROOT / "data" / "eval" / "golden"
TODAY = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
SPLITS = ("dev", "test")
TIME_WORDS = re.compile(
    r"(?<!\w)(recent|recently|last|lately|current|this|so far|now|active|today|month|week|year|ago)"
    r"(?!\w)",
    re.IGNORECASE,
)
SUPERLATIVE = re.compile(
    r"(?<!\w)(top|most|highest|largest|best|worst|fewest|lowest|biggest)(?!\w)", re.IGNORECASE
)


def norm_sql(sql: str) -> str:
    return re.sub(r"\s+", " ", sql.strip().lower()).rstrip(";")


def parse(sql: str) -> exp.Expression:
    return sqlglot.parse_one(sql, read="postgres")


def base_tables(tree: exp.Expression, schema_names: set[str]) -> dict[str, str]:
    """alias-or-name -> real table name, for tables that exist in the schema."""
    out: dict[str, str] = {}
    for t in tree.find_all(exp.Table):
        name = t.name.lower()
        if name in schema_names:
            out[(t.alias_or_name or name).lower()] = name
    return out


def touched_columns(tree: exp.Expression, schema: dict[str, set[str]]) -> set[tuple[str, str]]:
    """(table, column) pairs the query references. Unqualified names resolve via the schema."""
    tables = base_tables(tree, set(schema))
    found: set[tuple[str, str]] = set()
    for col in tree.find_all(exp.Column):
        cname = col.name.lower()
        qual = (col.table or "").lower()
        if qual and qual in tables:
            found.add((tables[qual], cname))
            continue
        for t in sorted(set(tables.values())):
            if cname in schema[t]:
                found.add((t, cname))
    return found


def run(conn, dialect, dictionary, sql: str):
    guarded = guard_sql(
        sql,
        dialect=dialect,
        allowed_tables=set(dictionary.tables),
        blocked_columns=dictionary.blocked_columns(),
    )
    return run_guarded(conn, guarded.sql)


def analyse(conn, dialect, dictionary, schema, pii, items, split, domain_of) -> dict:
    rows_out: dict[str, dict] = {}
    for it in items:
        rec: dict = {"item": it, "split": split[it.id], "domain": domain_of[it.id]}
        tree = parse(it.sql)
        top = tree.this if isinstance(tree, exp.Subquery) else tree
        rec["joins"] = len(list(tree.find_all(exp.Join)))
        rec["tables"] = sorted(set(base_tables(tree, set(schema)).values()))
        rec["cols"] = touched_columns(tree, schema)
        rec["has_order"] = bool(top.args.get("order"))
        rec["has_limit"] = bool(top.args.get("limit"))
        rec["has_where"] = bool(top.args.get("where"))
        rec["has_group"] = bool(top.args.get("group"))
        rec["pii_touched"] = sorted(rec["cols"] & pii)
        try:
            res = run(conn, dialect, dictionary, it.sql)
            rec["exec_error"] = None
        except (GuardViolation, psycopg.Error, QueryTimeout) as exc:
            res = None
            rec["exec_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        rec["result"] = res
        rec["nrows"] = len(res.rows) if res else None
        rec["zero_rows"] = res is not None and len(res.rows) == 0
        rec["single_null_zero"] = (
            res is not None and len(res.rows) == 1 and all(v in (None, 0, 0.0) for v in res.rows[0])
        )
        rec["tiny"] = res is not None and len(res.rows) <= 1
        # Filter-effect check: drop the top-level WHERE and see whether the answer changes.
        rec["where_no_effect"] = None
        if rec["has_where"] and res is not None and not isinstance(tree, exp.Union):
            stripped = top.copy()
            stripped.set("where", None)
            try:
                alt = run(conn, dialect, dictionary, stripped.sql(dialect="postgres"))
                rec["where_no_effect"] = results_match(
                    res.rows, alt.rows, order_matters=it.order_matters
                )
            except (GuardViolation, psycopg.Error, QueryTimeout):
                rec["where_no_effect"] = None
        rows_out[it.id] = rec
    return rows_out


def report_split(rows_out: dict, items) -> None:
    print("\n## 1. Per split: difficulty, domain, joins, tables, ORDER/LIMIT")
    for s in SPLITS:
        rs = [r for r in rows_out.values() if r["split"] == s]
        n = len(rs)
        diff = collections.Counter(r["item"].difficulty for r in rs)
        dom = collections.Counter(r["domain"] for r in rs)
        joins = collections.Counter(min(r["joins"], 4) for r in rs)
        print(
            f"{s} n={n} difficulty={dict(diff)} domain={dict(sorted(dom.items()))}\n"
            f"  joins(0,1,2,3,4+)={[joins.get(k, 0) for k in range(5)]} "
            f"mean_tables={sum(len(r['tables']) for r in rs) / n:.2f} "
            f"order_by={sum(r['has_order'] for r in rs)} limit={sum(r['has_limit'] for r in rs)} "
            f"order_matters={sum(r['item'].order_matters for r in rs)} "
            f"expect_empty={sum(r['item'].expect_empty for r in rs)} "
            f"group_by={sum(r['has_group'] for r in rs)} "
            f"exec_error={sum(r['exec_error'] is not None for r in rs)}"
        )
        tags = collections.Counter(t for r in rs for t in r["item"].tags)
        print(f"  top tags: {tags.most_common(14)}")


def report_degeneracy(rows_out: dict) -> None:
    print("\n## 2. Execution and degeneracy (heuristic for the last three flags)")
    for rid, r in rows_out.items():
        flags = []
        if r["exec_error"]:
            flags.append("EXEC_ERROR " + r["exec_error"])
        if r["zero_rows"]:
            flags.append("zero_rows")
        if r["single_null_zero"]:
            flags.append("single_row_0_or_null")
        if r["where_no_effect"]:
            flags.append("WHERE_has_no_effect_on_data")
        if r["pii_touched"]:
            flags.append(f"PII {r['pii_touched']}")
        if r["tiny"] and not r["zero_rows"] and not r["single_null_zero"]:
            flags.append("<=1_row")
        if flags:
            print(f"{rid} [{r['split']}] rows={r['nrows']}: " + "; ".join(flags))


def report_ambiguity(rows_out: dict, items) -> None:
    print("\n## 3. Ambiguity heuristics (pointers for manual reading)")
    for it in items:
        r = rows_out[it.id]
        q = it.question
        notes = []
        has_time_sql = re.search(r"interval|date_trunc|TIMESTAMPTZ|CURRENT", it.sql, re.I)
        if TIME_WORDS.search(q) and not has_time_sql:
            notes.append("time word in question, no time filter in SQL")
        if has_time_sql and not TIME_WORDS.search(q):
            notes.append("time filter in SQL, no time word in question")
        if re.search(r"revenue", q, re.I) and not re.search(r"order|invoice", q, re.I):
            notes.append("revenue without orders/invoices wording")
        if re.search(r"customer", q, re.I) and "users" in r["tables"]:
            notes.append("'customer' but SQL uses users")
        if SUPERLATIVE.search(q) and not r["has_limit"]:
            notes.append("superlative without LIMIT (ties?)")
        if notes:
            print(f"{it.id} [{r['split']}] {it.difficulty}: " + "; ".join(notes))


def report_duplicates(items, split) -> None:
    print("\n## 4. Duplicates (same normalized SQL, or question similarity > 0.85)")
    for a, b in itertools.combinations(items, 2):
        same = norm_sql(a.sql) == norm_sql(b.sql)
        qr = difflib.SequenceMatcher(None, a.question.lower(), b.question.lower()).ratio()
        if same or qr > 0.85:
            print(
                f"{a.id}[{split[a.id]}] ~ {b.id}[{split[b.id]}] same_sql={same} "
                f"question_ratio={qr:.2f} same_template={a.template == b.template}"
            )


def report_order(rows_out: dict, items) -> None:
    print("\n## 5. Order sensitivity")
    for it in items:
        r = rows_out[it.id]
        if it.order_matters and not r["has_order"]:
            print(f"{it.id}: order_matters=true but no ORDER BY")
        if not it.order_matters and r["has_order"] and r["has_limit"]:
            print(f"{it.id} [{r['split']}]: order_matters=false but ORDER BY + LIMIT")
        if it.order_matters and r["has_order"] and not r["has_limit"]:
            print(f"{it.id} [{r['split']}]: order_matters=true, ORDER BY without LIMIT")


def report_coverage(rows_out: dict, schema: dict[str, set[str]], dictionary) -> None:
    print("\n## 6. Coverage: tables and columns never touched by a golden item")
    touched_t = collections.Counter(t for r in rows_out.values() for t in r["tables"])
    touched_c = set().union(*(r["cols"] for r in rows_out.values()))
    print(
        f"tables touched {len(touched_t)}/{len(schema)}; "
        f"never: {sorted(set(schema) - set(touched_t))}"
    )
    total = sum(len(v) for v in schema.values())
    untouched = {
        t: sorted(c for c in cols if (t, c) not in touched_c) for t, cols in schema.items()
    }
    print(f"columns touched {total - sum(len(v) for v in untouched.values())}/{total}")
    for t, cols in untouched.items():
        if cols and t in touched_t:
            pii_cols = [
                c
                for c in cols
                if dictionary.tables[t].columns.get(c) and dictionary.tables[t].columns[c].pii
            ]
            print(f"  {t}: {cols}" + (f"  (PII among them: {pii_cols})" if pii_cols else ""))
    for s in SPLITS:
        cnt = collections.Counter(
            t for r in rows_out.values() if r["split"] == s for t in r["tables"]
        )
        print(f"  tables never touched in {s}: {len(set(schema) - set(cnt))}")


def report_metrics(rows_out: dict, items, schema, dictionary) -> None:
    print("\n## 6b. Dictionary metrics vs golden items (same tables + same string literals)")
    for mid, metric in dictionary.metrics.items():
        rendered = render_metric_sql(metric, TODAY)
        tree = parse(rendered)
        mtabs = sorted(set(base_tables(tree, set(schema)).values()))
        lits = {lit.name.lower() for lit in tree.find_all(exp.Literal) if lit.is_string}
        hits: dict[str, list[str]] = {"dev": [], "test": []}
        for it in items:
            r = rows_out[it.id]
            if r["tables"] == mtabs and all(lit in norm_sql(it.sql) for lit in lits):
                hits[r["split"]].append(it.id)
        print(
            f"{mid}: tables={mtabs} literals={sorted(lits)} "
            f"dev={len(hits['dev'])} {hits['dev'][:4]} test={len(hits['test'])} {hits['test'][:4]}"
        )


def main() -> int:
    argparse.ArgumentParser(description=__doc__).parse_args()
    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    dialect = get_dialect(profile.dialect)
    items: list[GoldenItem] = load_all_golden(GOLDEN_DIR)
    domain_of = {
        it.id: path.stem
        for path in sorted(GOLDEN_DIR.glob("*.yaml"))
        for it in load_golden_file(path).items
    }
    split = {i.id: split_of(i.template) for i in items}

    with psycopg.connect(Settings.from_env().ro_dsn) as conn:
        info = dialect.introspect(conn, profile.schema_name)
        schema = {t.name: {c.name for c in t.columns} for t in info.tables}
        pii = {
            (t, c)
            for t, tab in dictionary.tables.items()
            for c, col in tab.columns.items()
            if col.pii
        }
        rows_out = analyse(conn, dialect, dictionary, schema, pii, items, split, domain_of)

    counts = {s: sum(v == s for v in split.values()) for s in SPLITS}
    print(f"items={len(items)} " + " ".join(f"{s}={n}" for s, n in counts.items()))
    report_split(rows_out, items)
    report_degeneracy(rows_out)
    report_ambiguity(rows_out, items)
    report_duplicates(items, split)
    report_order(rows_out, items)
    report_coverage(rows_out, schema, dictionary)
    report_metrics(rows_out, items, schema, dictionary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
