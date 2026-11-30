"""Build data/training/ (v3) from the verified pool plus optional verbalized, repair, abstain rows.



Two steps:

  python -m training.data_gen.build_dataset --export-pool data/training/pool.jsonl

      templates -> Verifier -> stratify; writes verified records {sql, tables, pattern, template,

      question} (no messages). Slow: every query runs twice. Needs the database.

  python -m training.data_gen.build_dataset --assemble [--verbalized P] [--repair P]

      [--abstain P --with-abstain] [--pool P] [--out-dir DIR]

      builds chat rows, composition targets, splits and manifest. Needs the database (schema).



Context is built the way serving builds it: gold tables (from the SQL) plus 1-3 distractors ranked

by BM25 (rank_tables), capped at MAX_CONTEXT_TABLES; about FALLBACK_SHARE of rows show all tables.

Deterministic for a given seed. Prompts come only from t2sql.generation.prompt.build_messages.



Split: whole templates go to val (about VAL_PERCENT, frozen hash). For a seeded

PARA_HOLDOUT_PERCENT of train SQLs, all LLM-paraphrase rows go to val_paraphrase.jsonl instead

(their template row stays in train). Each row carries `meta` (pattern, template, kind, style,

tables); the trainer only reads `messages`.

"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import random
import re
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from t2sql.retrieval.retrieve import FALLBACK_DETAILED

SEED = 0

MAX_CONTEXT_TABLES = 6

FALLBACK_SHARE = 0.10  # rows built the way serving builds its fallback

VAL_PERCENT = 10

PARA_HOLDOUT_PERCENT = 5  # train SQLs whose paraphrases are held out (val_paraphrase)

SPLIT_SALT = "build_dataset:v2"

CURVE_FRACTIONS = {"train_25": 0.25, "train_50": 0.50}

RANK_K = 6

SHAPE_CAP = 4  # Verifier shape_cap used by --export-pool (when the parameter exists)

PROGRESS_EVERY = 100

PARAPHRASE_PER_SQL = 3

PATTERN_CAP = 0.15  # no pattern above this share of the assembled rows

SKELETON_CAP = 8  # verified rows per SQL skeleton before assembly

TARGET_SHARES = {
    "template": 0.33,
    "paraphrase": 0.33,
    "schema_shuffle": 0.15,
    "repair": 0.10,
    "abstain": 0.0,  # only with --with-abstain
}

SHARE_TOLERANCE = 0.05  # audit warns (does not fail) beyond this

SHUFFLE_SLACK = 0.03  # schema_shuffle may exceed its target by at most this


def template_key(cand) -> str:
    """The unit held out to val as a whole: the template if given, else pattern|primary table."""

    template = getattr(cand, "template", None)

    if template:
        return template

    tables = getattr(cand, "tables", None) or ()

    return f"{cand.pattern}|{tables[0] if tables else ''}"


def to_record(
    cand,
    context: str,
    today,
    kind: str = "template",
    tables: tuple[str, ...] | None = None,
    style: str = "template",
) -> dict:

    from t2sql.generation.prompt import build_messages

    messages = build_messages(cand.question, context, today)

    answer = json.dumps({"sql": cand.sql, "assumptions": []}, ensure_ascii=False)

    return {
        "messages": [*messages, {"role": "assistant", "content": answer}],
        "meta": {
            "pattern": cand.pattern,
            "template": template_key(cand),
            "kind": kind,
            "style": style,
            "tables": sorted(tables or ()),
        },
    }


def is_val(template: str, percent: int = VAL_PERCENT) -> bool:

    digest = hashlib.sha256(f"{SPLIT_SALT}:{template}".encode()).digest()

    return digest[0] * 100 // 256 < percent


def in_paraphrase_holdout(sql: str, seed: int = SEED) -> bool:

    digest = hashlib.sha256(f"{seed}:para:{sql}".encode()).digest()

    return digest[0] * 100 // 256 < PARA_HOLDOUT_PERCENT


def pick_context_tables(
    gold: list[str],
    ranked: list[str],
    all_tables: list[str],
    rng_key: str,
    cap: int = MAX_CONTEXT_TABLES,
) -> tuple[set[str], bool]:
    """(detailed tables, catalog). Normal rows: gold plus 1-3 distractors (top ranked non-gold

    first), at most `cap`. Fallback rows (FALLBACK_SHARE): serving's fallback format, i.e. a names

    catalog plus full detail for at most FALLBACK_DETAILED tables; gold is always detailed.



    `ranked` is rank_tables output for the question (best first). Filled from a seeded sample of

    the rest only when ranking has too few non-gold names.

    """

    rng = random.Random(rng_key)

    fallback = rng.random() < FALLBACK_SHARE

    if fallback:
        cap = FALLBACK_DETAILED

    room = cap - len(gold)

    if room <= 0:
        return set(gold), fallback

    n = min(rng.randint(1, 3), room)

    picked = [t for t in ranked if t not in gold][:n]

    if len(picked) < n:
        rest = sorted(t for t in all_tables if t not in gold and t not in picked)

        picked += rng.sample(rest, min(n - len(picked), len(rest)))

    return set(gold) | set(picked), fallback


def stratify(cands: list, max_share: float = 0.15, seed: int = 0) -> list:
    """Cap every pattern at max_share of the result (deterministic sample, original order)."""

    counts = Counter(c.pattern for c in cands)

    cap = 1

    while cap + 1 <= max_share * sum(min(v, cap + 1) for v in counts.values()):
        cap += 1

    rng = random.Random(seed)

    keep: set[int] = set()

    for pat in sorted(counts):
        idx = [i for i, c in enumerate(cands) if c.pattern == pat]

        keep.update(rng.sample(idx, min(cap, len(idx))))

    return [c for i, c in enumerate(cands) if i in keep]


def cap_skeletons(rows: list, cap: int, seed: int, sqlglot_name: str | None) -> list:
    """At most `cap` rows per SQL skeleton (seeded choice, original order kept)."""

    from training.data_gen.verify import sql_shape

    rng = random.Random(f"skeleton:{seed}")

    order = list(range(len(rows)))

    rng.shuffle(order)

    used: Counter = Counter()

    keep = []

    for i in order:
        shape = sql_shape(rows[i]["sql"], sqlglot_name)

        if used[shape] < cap:
            used[shape] += 1

            keep.append(i)

    return [rows[i] for i in sorted(keep)]


def curve_subsets(train: list[dict], seed: int = SEED) -> dict[str, list[dict]]:
    """Nested learning-curve subsets: train_25 is contained in train_50, which is in train."""

    order = list(range(len(train)))

    random.Random(f"curve:{seed}").shuffle(order)

    out = {}

    for name, frac in CURVE_FRACTIONS.items():
        chosen = sorted(order[: round(len(train) * frac)])

        out[name] = [train[i] for i in chosen]

    return out


def load_extra(path: Path) -> list[dict]:
    """Extra chat rows (repair pairs, abstention). Each gets meta.kind (row 'kind' or file stem)."""

    rows = []

    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue

        raw = json.loads(line)

        meta = dict(raw.get("meta") or {})

        meta["kind"] = raw.get("kind") or meta.get("kind") or path.stem

        meta.setdefault("pattern", meta["kind"])

        digest = hashlib.sha256(line.encode("utf-8")).hexdigest()

        meta.setdefault("template", f"{meta['kind']}|{digest}")

        meta.setdefault("tables", [])

        meta.setdefault("style", meta["kind"])

        rows.append({"messages": raw["messages"], "meta": meta})

    return rows


def pool_records(kept: list) -> list[dict]:
    """Verified candidates as plain records, sorted so the export is deterministic."""

    rows = [
        {
            "sql": c.sql,
            "tables": list(c.gold_tables),
            "pattern": c.pattern,
            "template": template_key(c),
            "question": c.question,
        }
        for c in kept
    ]

    return sorted(rows, key=lambda r: (r["pattern"], r["template"], r["sql"], r["question"]))


def verify_with_progress(cands: list, verifier, out=print) -> list:
    """Verify all candidates, printing progress every PROGRESS_EVERY executed (flushed).



    shape_cap > 1 uses Verifier.filter (exact-SQL dedupe + literal-coverage choice); the

    streaming check() path is kept for shape_cap == 1.

    """

    if getattr(verifier, "shape_cap", 1) > 1:
        verifier.progress = lambda n: out(
            f"executed {n} candidates ({len(cands)} generated)", flush=True
        )

        kept = verifier.filter(cands)

        out(f"verified {len(cands)} candidates, kept {len(kept)}", flush=True)

        return kept

    kept = []

    for i, cand in enumerate(cands, 1):
        reason = verifier.check(cand)

        if reason is None:
            kept.append(cand)

        else:
            verifier.rejected[reason] += 1

        if i % PROGRESS_EVERY == 0 or i == len(cands):
            out(f"verified {i}/{len(cands)} candidates, kept {len(kept)}", flush=True)

    return kept


def make_verifier(execute, shapes, questions, sqlglot_name, shape_cap: int = SHAPE_CAP):
    """Verifier with shape_cap when this checkout's Verifier accepts it (else the old behaviour)."""

    from training.data_gen.verify import Verifier

    params = inspect.signature(Verifier).parameters

    extra = {"shape_cap": shape_cap} if "shape_cap" in params else {}

    return Verifier(execute, shapes, questions, sqlglot_name, **extra), bool("shape_cap" in extra)


# ---------------------------------------------------------------- assembly (pure, testable)


def paraphrase_rows(verbalized: list[dict], seed: int = SEED) -> list[dict]:
    """One pool-like record per (SQL, question candidate), at most PARAPHRASE_PER_SQL per SQL."""

    out = []

    for row in verbalized:
        sql = str(row.get("sql") or "").strip()

        tables = list(row.get("tables") or [])

        pattern = row.get("pattern") or "unknown"

        template = row.get("template") or template_key(
            SimpleNamespace(pattern=pattern, tables=tables)
        )

        for cand in (row.get("candidates") or [])[:PARAPHRASE_PER_SQL]:
            question = str(cand.get("question") or "").strip()

            if not sql or not question:
                continue

            out.append(
                {
                    "sql": sql,
                    "tables": tables,
                    "pattern": pattern,
                    "template": template,
                    "question": question,
                    "style": cand.get("style") or "unknown",
                }
            )

    return out


def _chat(rec: dict, context: str, today, kind: str, style: str) -> dict:

    cand = SimpleNamespace(
        question=rec["question"],
        sql=rec["sql"],
        pattern=rec["pattern"],
        template=rec["template"],
    )

    return to_record(
        cand, context, today, kind=kind, tables=tuple(rec.get("tables") or ()), style=style
    )


def compose_counts(avail: dict[str, int], active_schema: bool) -> tuple[dict, float]:
    """How many rows of each kind to take: targets renormalised over the kinds that exist.



    `avail` counts template/paraphrase/repair rows. Schema-shuffle is taken from template and

    paraphrase rows, so it is active when either exists. Returns (counts, N) where N is the

    assembled size implied by the scarcest kind.

    """

    shares = {}

    for kind in ("template", "paraphrase", "repair"):
        if avail.get(kind, 0) > 0 and TARGET_SHARES[kind] > 0:
            shares[kind] = TARGET_SHARES[kind]

    if active_schema and TARGET_SHARES["schema_shuffle"] > 0:
        shares["schema_shuffle"] = TARGET_SHARES["schema_shuffle"]

    total = sum(shares.values())

    if not total:
        return {}, 0.0

    shares = {k: v / total for k, v in shares.items()}

    # Size N: the first kind to run out (among template/paraphrase/repair) limits everything.

    limits = [avail[k] / shares[k] for k in shares if k in avail]

    size = min(limits) if limits else 0.0

    counts = {
        k: min(avail.get(k, 0), int(share * size))
        for k, share in shares.items()
        if k != "schema_shuffle"
    }

    counts["schema_shuffle"] = int(shares.get("schema_shuffle", 0) * size)

    return counts, size


def cap_patterns(rows: list[dict], share: float = PATTERN_CAP, seed: int = SEED) -> list[dict]:
    """Drop surplus rows of any pattern above `share` of the total (seeded, until stable)."""

    rng = random.Random(f"pattern_cap:{seed}")

    rows = list(rows)

    if rows and len({r["meta"]["pattern"] for r in rows}) * share < 1:
        return rows  # too few patterns for the cap to be met: keep everything

    for _ in range(20):
        counts = Counter(r["meta"]["pattern"] for r in rows)

        limit = share * len(rows)

        over = {p: c for p, c in counts.items() if c > limit}

        if not over:
            break

        drop: set[int] = set()

        for pat, count in over.items():
            idx = [i for i, r in enumerate(rows) if r["meta"]["pattern"] == pat]

            drop.update(rng.sample(idx, count - int(limit)))

        rows = [r for i, r in enumerate(rows) if i not in drop]

    return rows


def assemble(
    pool: list[dict],
    verbalized: list[dict],
    repair: list[dict],
    abstain: list[dict],
    *,
    context_for,
    shuffle_fn,
    dictionary,
    ref_now,
    seed: int = SEED,
    with_abstain: bool = False,
    sqlglot_name: str | None = None,
) -> tuple[dict[str, list[dict]], dict]:
    """Chat rows for every split plus composition stats.



    context_for(record) -> context text; shuffle_fn(rows, fraction) -> schema-shuffled rows;

    dictionary/ref_now feed assumptions. Repair and abstain rows come in already built.

    """

    from training.data_gen.assumptions import with_assumptions

    stats: dict = {"missing": [], "requested": {}}

    if not pool:
        stats["missing"].append("pool")

    skel = cap_skeletons(pool, SKELETON_CAP, seed, sqlglot_name) if pool else []

    today = ref_now

    template_all = [_chat(r, context_for(r), today, "template", "template") for r in skel]

    if not verbalized:
        stats["missing"].append("verbalized")

    if not repair:
        stats["missing"].append("repair")

    # Whole templates go to val; a seeded share of train SQLs has ALL its paraphrases held out.

    templates_train = [r for r in template_all if not is_val(r["meta"]["template"])]

    templates_val = [r for r in template_all if is_val(r["meta"]["template"])]

    train_sqls = {r["sql"] for r in skel if not is_val(r["template"])}

    held_out, para_train, para_val = [], [], []

    for rec in paraphrase_rows(verbalized, seed):
        chat = _chat(rec, context_for(rec), today, "paraphrase", rec["style"])

        if is_val(chat["meta"]["template"]):
            para_val.append(chat)

        elif rec["sql"] in train_sqls and in_paraphrase_holdout(rec["sql"], seed):
            held_out.append(chat)

        else:
            para_train.append(chat)

    if para_train and not held_out:
        # val_paraphrase must not be empty while paraphrases exist: hold out the SQL with the

        # lowest seeded score (its template row stays in train).

        def sql_of(rec: dict) -> str:

            return json.loads(rec["messages"][-1]["content"])["sql"]

        sqls = {sql_of(r) for r in para_train}

        forced = min(sqls, key=lambda q: hashlib.sha256(f"{seed}:force:{q}".encode()).digest())

        held_out = [r for r in para_train if sql_of(r) == forced]

        para_train = [r for r in para_train if sql_of(r) != forced]

        stats["val_paraphrase_forced"] = len(held_out)

    rng = random.Random(f"assemble:{seed}")

    avail = {
        "template": len(templates_train),
        "paraphrase": len(para_train),
        "repair": len(repair),
    }

    stats["requested"] = dict(avail)

    counts, size = compose_counts(avail, active_schema=bool(templates_train or para_train))

    stats["size_estimate"] = round(size, 1)

    def take(rows: list, n: int) -> list:

        return [rows[i] for i in sorted(rng.sample(range(len(rows)), min(n, len(rows))))]

    # Assumptions go on template and paraphrase rows first; shuffled copies inherit them.

    chosen_t = [
        with_assumptions(r, dictionary, ref_now)
        for r in take(templates_train, counts.get("template", 0))
    ]

    chosen_p = [
        with_assumptions(r, dictionary, ref_now)
        for r in take(para_train, counts.get("paraphrase", 0))
    ]

    chosen_r = take(repair, counts.get("repair", 0))

    source = chosen_t + chosen_p

    shuffled = []

    n_shuffle = counts.get("schema_shuffle", 0)

    if source and n_shuffle:
        fraction = min(1.0, n_shuffle / len(source) * 1.2)

        for rec in shuffle_fn(source, fraction)[:n_shuffle]:
            rec["meta"]["kind"] = "schema_shuffle"

            rec["meta"]["style"] = "schema_shuffle"

            shuffled.append(rec)

    if n_shuffle and len(shuffled) < n_shuffle:
        stats["shuffle_short"] = n_shuffle - len(shuffled)

    base = chosen_t + chosen_p + chosen_r

    # schema_shuffle may exceed its target share by at most SHUFFLE_SLACK (cap, not floor).

    max_shuffle = int(
        (TARGET_SHARES["schema_shuffle"] + SHUFFLE_SLACK)
        * len(base)
        / (1 - TARGET_SHARES["schema_shuffle"] - SHUFFLE_SLACK)
    )

    if len(shuffled) > max_shuffle:
        stats["shuffle_capped"] = len(shuffled) - max_shuffle

        shuffled = shuffled[:max_shuffle]

    train = cap_patterns(base + shuffled, seed=seed)

    if with_abstain:
        train += list(abstain)

        if not abstain:
            stats["missing"].append("abstain")

    elif abstain:
        stats["abstain_excluded"] = len(abstain)

    val = [with_assumptions(r, dictionary, ref_now) for r in templates_val + para_val]

    val_para = [with_assumptions(r, dictionary, ref_now) for r in held_out]

    files = {"train": train, "val": val, "val_paraphrase": val_para}

    return files, stats


# ---------------------------------------------------------------- output


def write_jsonl(records: list[dict], out: Path) -> str:
    """Write rows and return the SHA-256 of the file bytes."""

    out.parent.mkdir(parents=True, exist_ok=True)

    data = "".join(json.dumps(rec, ensure_ascii=False) + "\n" for rec in records).encode("utf-8")

    out.write_bytes(data)

    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:

    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_manifest(
    files: dict[str, list[dict]],
    hashes: dict[str, str],
    seed: int,
    *,
    inputs: dict | None = None,
    stats: dict | None = None,
    shape_cap: int | None = None,
) -> dict:

    from t2sql.generation.prompt import PROMPT_VERSION

    total = sum(len(rows) for name, rows in files.items() if name in ("train", "val"))

    train = files.get("train", [])

    kinds = Counter(r["meta"]["kind"] for r in train)

    return {
        "prompt_version": PROMPT_VERSION,
        "seed": seed,
        "shape_cap": shape_cap,
        "max_context_tables": MAX_CONTEXT_TABLES,
        "fallback_share": FALLBACK_SHARE,
        "val_percent": VAL_PERCENT,
        "para_holdout_percent": PARA_HOLDOUT_PERCENT,
        "target_shares": TARGET_SHARES,
        "actual_train_shares": {k: round(v / len(train), 3) for k, v in kinds.items()}
        if train
        else {},
        "inputs": inputs or {},
        "stats": stats or {},
        "files": {
            name: {
                "rows": len(rows),
                "sha256": hashes[name],
                "per_kind": dict(Counter(r["meta"]["kind"] for r in rows)),
                "per_pattern": dict(Counter(r["meta"]["pattern"] for r in rows)),
                "per_style": dict(Counter(r["meta"].get("style", "template") for r in rows)),
            }
            for name, rows in files.items()
        },
        "total_train_val": total,
    }


def add_curves(files: dict[str, list[dict]], seed: int = SEED) -> None:

    files.update(curve_subsets(files["train"], seed))


# ---------------------------------------------------------------- CLI


# ---------------------------------------------------------------- arms (ablation sets)

# Arms are nested: each adds one kind to the previous arm. They share the same base train rows

# (every train template row), the same paraphrase rows (drawn once, same seed), and the same

# val and val_paraphrase rows, so only the added kinds differ.

ARMS = {
    "A1": {"kinds": ("template", "paraphrase"), "note": "template + paraphrase"},
    "A2": {
        "kinds": ("template", "paraphrase", "schema_shuffle"),
        "note": "A1 + schema_shuffle (the default assembly)",
    },
    "A3": {
        "kinds": ("template", "paraphrase", "schema_shuffle", "repair"),
        "note": "A2 + repair pairs",
    },
    "A4": {
        "kinds": ("template", "paraphrase", "schema_shuffle", "repair", "abstain"),
        "note": "A3 + abstention rows; BLOCKED until the refusal contract exists "
        "(added only with --with-abstain)",
    },
}


def _split_paraphrases(pool, verbalized, context_for, ref_now, seed, sqlglot_name):
    """Shared base split for arms: (template_train, template_val, para_train, para_val, held)."""

    skel = cap_skeletons(pool, SKELETON_CAP, seed, sqlglot_name) if pool else []

    template_all = [_chat(r, context_for(r), ref_now, "template", "template") for r in skel]

    templates_train = [r for r in template_all if not is_val(r["meta"]["template"])]

    templates_val = [r for r in template_all if is_val(r["meta"]["template"])]

    train_sqls = {r["sql"] for r in skel if not is_val(r["template"])}

    held, para_train, para_val = [], [], []

    for rec in paraphrase_rows(verbalized, seed):
        chat = _chat(rec, context_for(rec), ref_now, "paraphrase", rec["style"])

        if is_val(chat["meta"]["template"]):
            para_val.append(chat)

        elif rec["sql"] in train_sqls and in_paraphrase_holdout(rec["sql"], seed):
            held.append(chat)

        else:
            para_train.append(chat)

    if para_train and not held:

        def sql_of(rec: dict) -> str:

            return json.loads(rec["messages"][-1]["content"])["sql"]

        sqls = {sql_of(r) for r in para_train}

        forced = min(sqls, key=lambda q: hashlib.sha256(f"{seed}:force:{q}".encode()).digest())

        held = [r for r in para_train if sql_of(r) == forced]

        para_train = [r for r in para_train if sql_of(r) != forced]

    return templates_train, templates_val, para_train, para_val, held


def assemble_arm(
    pool: list[dict],
    verbalized: list[dict],
    repair: list[dict],
    abstain: list[dict],
    *,
    arm: str,
    context_for,
    shuffle_fn,
    dictionary,
    ref_now,
    seed: int = SEED,
    with_abstain: bool = False,
    sqlglot_name: str | None = None,
) -> tuple[dict[str, list[dict]], dict]:
    """Rows for one arm (see ARMS). Counts follow TARGET_SHARES relative to the template rows."""

    from training.data_gen.assumptions import with_assumptions

    if arm not in ARMS:
        raise ValueError(f"unknown arm {arm!r}; choose from {sorted(ARMS)}")

    if dictionary is None:  # load once: with_assumptions would reload it per row
        from training.data_gen.assumptions import DICTIONARY_PATH

        from t2sql.retrieval.dictionary import load_dictionary

        dictionary = load_dictionary(DICTIONARY_PATH)

    kinds = ARMS[arm]["kinds"]

    base_t, val_t, para_train, para_val, held = _split_paraphrases(
        pool, verbalized, context_for, ref_now, seed, sqlglot_name
    )

    stats: dict = {"arm": arm, "kinds": list(kinds), "notes": [], "requested": {}}

    unit = TARGET_SHARES["template"]

    base = [with_assumptions(r, dictionary, ref_now) for r in base_t]

    def want(kind: str) -> int:

        return round(len(base) * TARGET_SHARES[kind] / unit)

    rng = random.Random(f"arm:{seed}")

    chosen_p: list[dict] = []

    if "paraphrase" in kinds:
        n = min(want("paraphrase"), len(para_train))

        chosen_p = [
            with_assumptions(r, dictionary, ref_now)
            for r in [para_train[i] for i in sorted(rng.sample(range(len(para_train)), n))]
        ]

        stats["shortfall_paraphrase"] = want("paraphrase") - n

    chosen_r: list[dict] = []

    if "repair" in kinds:
        if repair:
            n = min(want("repair"), len(repair))

            chosen_r = [repair[i] for i in sorted(rng.sample(range(len(repair)), n))]

            stats["shortfall_repair"] = want("repair") - n

        else:
            stats["notes"].append("repair input missing: arm has no repair rows")

    shuffled: list[dict] = []

    if "schema_shuffle" in kinds:
        source = base + chosen_p

        target = want("schema_shuffle")

        if source and target:
            fraction = min(1.0, target / len(source) * 1.2)

            shuffled = list(shuffle_fn(source, fraction))[:target]

        slack = TARGET_SHARES["schema_shuffle"] + SHUFFLE_SLACK

        base_total = len(base) + len(chosen_p) + len(chosen_r)

        max_shuffle = int(slack * base_total / (1 - slack))

        if len(shuffled) > max_shuffle:
            stats["shuffle_capped"] = len(shuffled) - max_shuffle

            shuffled = shuffled[:max_shuffle]

        for rec in shuffled:
            rec["meta"]["kind"] = "schema_shuffle"

            rec["meta"]["style"] = "schema_shuffle"

    train = base + chosen_p + chosen_r + shuffled

    if "abstain" in kinds:
        if with_abstain:
            train += list(abstain)

        else:
            stats["notes"].append(ARMS[arm]["note"])

    counts = Counter(r["meta"]["kind"] for r in train)

    stats["counts"] = dict(counts)

    stats["pattern_max_share"] = (
        round(
            max(Counter(r["meta"].get("pattern", r["meta"]["kind"]) for r in train).values())
            / len(train),
            3,
        )
        if train
        else 0.0
    )

    stats["note_pattern_cap"] = "not enforced in arms: enforcing it would drop shared base rows"

    val = [with_assumptions(r, dictionary, ref_now) for r in val_t + para_val]

    val_para = [with_assumptions(r, dictionary, ref_now) for r in held]

    return {"train": train, "val": val, "val_paraphrase": val_para}, stats


# ---------------------------------------------------------------- arm B1 (plan 08 section 2)

# B1 keeps one row per SQL shape budget: shares by join bucket, per-SQL and per-template caps,

# idiom and kind caps inside each bucket, and golden-twin removal over ALL golden items.

B1_TARGET_ROWS = 2000

B1_SHAPE_SHARES = {"join1": 0.25, "join2": 0.10, "multi_nojoin": 0.15, "single": 0.50}

B1_KIND_SHARES = {"schema_shuffle": 0.15, "repair": 0.10}  # share of each bucket

B1_IDIOM_SHARE = 0.25  # share of each bucket: rows with `AS n`, `ORDER BY n`, `IS NOT NULL`

B1_MAX_PER_SQL = 2  # counts every row with the same normalised SQL, copies included

B1_TWIN_RATIO = 0.9  # difflib ratio on normalised SQL, same rule as scripts/audit/leak_audit.py

B1_SINGLE_TEMPLATE_CAP = 25

B1_SHUFFLE_FRACTION = 0.3  # share of source rows offered as schema-shuffled copies

B1_SHUFFLE_KIND = "schema_shuffle"

B1_SKELETON_CAP = 12  # rows per structural skeleton (arm-wide), see b1_skeleton

B1_MIN_SKELETONS = 250  # preflight: a 2,000-row arm must span at least this many skeletons

B1_MAX_SKELETON_SHARE = 0.02  # preflight: no skeleton above 2% of train rows


def profile_sqlglot_name() -> str:
    """The sqlglot dialect name of the project profile (no dialect name is written here)."""

    from t2sql.core.config import REPO_ROOT
    from t2sql.core.profile import load_profile
    from t2sql.dialects import get_dialect

    return get_dialect(
        load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml").dialect
    ).sqlglot_name


def _parse(sql: str, sqlglot_name: str | None):

    import sqlglot

    try:
        return sqlglot.parse_one(sql, read=sqlglot_name)

    except Exception:  # unparseable SQL is never kept in B1
        return None


def norm_sql(sql: str, sqlglot_name: str | None) -> str:

    tree = _parse(sql, sqlglot_name)

    return tree.sql(dialect=sqlglot_name) if tree is not None else " ".join(sql.split())


def shape_bucket(sql: str, sqlglot_name: str | None) -> str:
    """join2 (2+ Join nodes), join1, multi_nojoin (2+ tables, no join: subquery/EXISTS), single."""

    from sqlglot import exp

    tree = _parse(sql, sqlglot_name)

    if tree is None:
        return "unparsed"

    joins = len(list(tree.find_all(exp.Join)))

    tables = {t.name.lower() for t in tree.find_all(exp.Table) if t.name}

    if joins >= 2:
        return "join2"

    if joins == 1:
        return "join1"

    return "multi_nojoin" if len(tables) >= 2 else "single"


def b1_skeleton(sql: str, sqlglot_name: str | None) -> tuple:
    """Structural skeleton: sorted table names, join count, and GROUP BY / HAVING / ORDER BY flags.



    Coarser than sql_shape on purpose: it is the grouping the templates collapse into.

    """

    from sqlglot import exp

    tree = _parse(sql, sqlglot_name)

    if tree is None:
        return ("unparsed", sql)

    tables = tuple(sorted({t.name.lower() for t in tree.find_all(exp.Table) if t.name}))

    joins = len(list(tree.find_all(exp.Join)))

    flags = (
        tree.find(exp.Group) is not None,
        tree.find(exp.Having) is not None,
        tree.find(exp.Order) is not None,
    )

    return (tables, joins, flags)


def is_idiom(sql: str, sqlglot_name: str | None) -> bool:
    """True for the generator habits capped at B1_IDIOM_SHARE: alias n, ORDER BY n, IS NOT NULL."""

    from sqlglot import exp

    tree = _parse(sql, sqlglot_name)

    if tree is None:
        return False

    if any(a.alias.lower() == "n" for a in tree.find_all(exp.Alias) if a.alias):
        return True

    if any(
        isinstance(o.this, exp.Column) and o.this.name.lower() == "n"
        for o in tree.find_all(exp.Ordered)
    ):
        return True

    return any(
        isinstance(n.this, exp.Is) and isinstance(n.this.expression, exp.Null)
        for n in tree.find_all(exp.Not)
    )


def golden_twin(norm: str, golden: list[tuple[str, str]], ratio: float = B1_TWIN_RATIO):
    """Id of the first golden item whose normalised SQL is within `ratio` (difflib), else None."""

    from difflib import SequenceMatcher

    for gid, gnorm in golden:
        sm = SequenceMatcher(None, norm, gnorm)

        if sm.real_quick_ratio() <= ratio or sm.quick_ratio() <= ratio:
            continue

        if sm.ratio() > ratio:
            return gid

    return None


def golden_norms(sqlglot_name: str | None) -> list[tuple[str, str]]:
    """(id, normalised SQL) for every golden item, dev and test alike."""

    from t2sql.core.config import REPO_ROOT
    from t2sql.validation.golden import load_all_golden

    return [
        (i.id, norm_sql(i.sql, sqlglot_name))
        for i in load_all_golden(REPO_ROOT / "data" / "eval" / "golden")
    ]


def _sql_of(rec: dict) -> str:

    try:
        return json.loads(rec["messages"][-1]["content"])["sql"]

    except (KeyError, ValueError, TypeError):
        return ""


def _question_of(rec: dict) -> str:

    user = rec["messages"][1]["content"]

    return user.split("## Question\n", 1)[1].strip() if "## Question\n" in user else ""


def _gate_verbalized(verbalized: list[dict], gate_reject) -> tuple[list[dict], Counter]:
    """Drop candidate questions that fail a paraphrase gate (before the 3-per-SQL cut)."""

    drops: Counter = Counter()

    out = []

    for row in verbalized:
        sql = str(row.get("sql") or "").strip()

        kept = []

        for cand in row.get("candidates") or []:
            question = str(cand.get("question") or "").strip()

            reason = gate_reject(question, sql, template_question=row.get("template_question"))

            if reason:
                drops[reason] += 1

            else:
                kept.append(cand)

        out.append({**row, "candidates": kept})

    return out, drops


def _select_b1(
    cands: list[dict],
    targets: dict[str, int],
    seed: int,
    idiom_allow: dict[str, int] | None = None,
):
    """Greedy seeded pick per bucket. Non-idiom rows first; idiom rows only up to idiom_allow[b].



    Per-bucket kind caps use the bucket target; SQL and template caps are arm-wide.

    """

    rng = random.Random(f"b1_select:{seed}")

    by_bucket: dict[str, list[dict]] = {b: [] for b in targets}

    for c in cands:
        if c["bucket"] in by_bucket:
            by_bucket[c["bucket"]].append(c)

    sql_used: Counter = Counter()

    tmpl_used: Counter = Counter()

    skel_used: Counter = Counter()

    chosen: dict[str, list[dict]] = {}

    for bucket, k in targets.items():
        plain = [c for c in by_bucket[bucket] if not c["idiom"]]

        idiomatic = [c for c in by_bucket[bucket] if c["idiom"]]

        rng.shuffle(plain)

        rng.shuffle(idiomatic)

        allow = idiom_allow[bucket] if idiom_allow is not None else k

        kind_lim = {kind: int(share * k) for kind, share in B1_KIND_SHARES.items()}

        kind_used: Counter = Counter()

        idiom_used = 0

        out: list[dict] = []

        for c in plain + idiomatic:
            if len(out) >= k:
                break

            if c["idiom"] and idiom_used >= allow:
                continue

            if c["kind"] in kind_lim and kind_used[c["kind"]] >= kind_lim[c["kind"]]:
                continue

            if c["tmpl_cap"] is not None and tmpl_used[c["template"]] >= c["tmpl_cap"]:
                continue

            keys = {c["sql_key"], c["origin_key"]}

            if any(sql_used[key] >= B1_MAX_PER_SQL for key in keys):
                continue

            if skel_used[c["skeleton"]] >= B1_SKELETON_CAP:
                continue

            skel_used[c["skeleton"]] += 1

            for key in keys:
                sql_used[key] += 1

            tmpl_used[c["template"]] += 1

            kind_used[c["kind"]] += 1

            idiom_used += int(c["idiom"])

            out.append(c)

        chosen[bucket] = out

    return chosen


def _largest_feasible_n(
    target: int, plain: dict[str, int], idiomatic: dict[str, int], idiom_share: float
) -> int:
    """Largest N whose shares fit the supply: each bucket needs round(share * N) rows, its plain

    rows first, and the idiom rows that remain must stay within B1_IDIOM_SHARE of N in total."""

    def feasible(n: int) -> bool:

        need = 0

        total = 0

        for bucket, share in B1_SHAPE_SHARES.items():
            x = round(share * n)

            if x > plain[bucket] + idiomatic[bucket]:
                return False

            need += max(0, x - plain[bucket])

            total += x

        return need <= int(idiom_share * total)

    lo, hi = 0, target

    while lo < hi:
        mid = (lo + hi + 1) // 2

        if feasible(mid):
            lo = mid

        else:
            hi = mid - 1

    return lo


def assemble_b1(
    pool: list[dict],
    verbalized: list[dict],
    repair: list[dict],
    *,
    context_for,
    shuffle_fn,
    dictionary,
    ref_now,
    golden: list[tuple[str, str]],
    sqlglot_name: str | None,
    gate_reject=None,
    definition_reject=None,
    target_rows: int = B1_TARGET_ROWS,
    seed: int = SEED,
    idiom_share: float = B1_IDIOM_SHARE,
) -> tuple[dict[str, list[dict]], dict]:
    """Arm B1 (docs/audit/08-training-plan.md section 2). Pure apart from the injected callables.



    Train rows are sampled per shape bucket. The size N is the largest value for which every

    bucket can reach its share; when a bucket runs short, N shrinks and the report says so.

    Val and val_paraphrase keep the split of _split_paraphrases (template-disjoint val).

    """

    from training.data_gen.assumptions import with_assumptions

    stats: dict = {"arm": "B1", "notes": [], "dropped": Counter()}

    if gate_reject is None:
        stats["notes"].append("paraphrase gates skipped: training.data_gen.gates not importable")

        verbalized_gated = verbalized

    else:
        verbalized_gated, gate_drops = _gate_verbalized(verbalized, gate_reject)

        stats["dropped"].update(gate_drops)

    base_t, val_t, para_t, para_v, held = _split_paraphrases(
        pool, verbalized_gated, context_for, ref_now, seed, sqlglot_name
    )

    try:
        from training.data_gen.templates import template_row_cap

    except ImportError:  # templates.py is being edited elsewhere; use the same constant
        template_row_cap = None

    twin_cache: dict[str, str | None] = {}

    twin_hits: Counter = Counter()

    def static_drop(rec: dict) -> str | None:

        sql, question = _sql_of(rec), _question_of(rec)

        norm = norm_sql(sql, sqlglot_name)

        if norm not in twin_cache:
            twin_cache[norm] = golden_twin(norm, golden)

        if twin_cache[norm] is not None:
            twin_hits[twin_cache[norm]] += 1

            return "golden_twin"

        if definition_reject is not None and definition_reject(question, sql):
            return "definition"

        return None

    def keep(rows: list[dict], label: str) -> list[dict]:

        out = []

        for rec in rows:
            reason = static_drop(rec)

            if reason:
                stats["dropped"][f"{label}:{reason}"] += 1

            else:
                out.append(rec)

        return out

    base_t = keep(base_t, "template")

    para_t = keep(para_t, "paraphrase")

    para_v = keep(para_v, "val_paraphrase")

    val_t = keep(val_t, "val")

    held = keep(held, "val_paraphrase_held")

    repair_kept = keep(list(repair), "repair")

    # Schema-shuffled copies come from the kept source rows (they carry the same SQL).

    copies = []

    if B1_SHUFFLE_KIND and base_t + para_t:
        for rec in shuffle_fn(base_t + para_t, B1_SHUFFLE_FRACTION):
            rec["meta"]["kind"] = B1_SHUFFLE_KIND

            rec["meta"]["style"] = B1_SHUFFLE_KIND

            copies.append(rec)

    cands: list[dict] = []

    for rec in [*base_t, *para_t, *repair_kept, *copies]:
        sql = _sql_of(rec)

        meta = rec["meta"]

        bucket = shape_bucket(sql, sqlglot_name)

        tables = tuple(meta.get("tables") or ())

        if template_row_cap is not None:
            tmpl_cap = template_row_cap(SimpleNamespace(tables=tables))

        else:
            tmpl_cap = B1_SINGLE_TEMPLATE_CAP if bucket == "single" else None

        origin = norm_sql(sql, sqlglot_name)

        cands.append(
            {
                "rec": rec,
                "bucket": bucket,
                "kind": meta.get("kind", ""),
                "template": meta.get("template", ""),
                "tmpl_cap": tmpl_cap,
                "sql_key": origin,
                "origin_key": origin,
                "idiom": is_idiom(sql, sqlglot_name),
                "skeleton": b1_skeleton(sql, sqlglot_name),
            }
        )

    # Supply after the arm-wide caps, then the largest N that fits it (no idiom excess).

    everything = {b: 10**9 for b in B1_SHAPE_SHARES}

    supply = _select_b1(cands, everything, seed, idiom_allow=everything)

    plain_supply = {b: sum(not c["idiom"] for c in supply[b]) for b in everything}

    idiom_supply = {b: sum(c["idiom"] for c in supply[b]) for b in everything}

    n_star = _largest_feasible_n(target_rows, plain_supply, idiom_supply, idiom_share)

    targets = {b: round(share * n_star) for b, share in B1_SHAPE_SHARES.items()}

    allow = {b: max(0, targets[b] - plain_supply[b]) for b in targets}

    chosen = _select_b1(cands, targets, seed, idiom_allow=allow)

    achieved = {b: len(chosen[b]) for b in targets}

    stats["target_rows"] = target_rows

    stats["idiom_share_cap"] = idiom_share

    stats["size_N"] = n_star

    stats["supply"] = {"plain": plain_supply, "idiom": idiom_supply}

    stats["bucket_target"] = targets

    stats["bucket_achieved"] = achieved

    stats["bucket_shortfall"] = {b: targets[b] - achieved[b] for b in targets}

    train_chosen = [c for b in targets for c in chosen[b]]

    train = [with_assumptions(c["rec"], dictionary, ref_now) for c in train_chosen]

    val = [with_assumptions(r, dictionary, ref_now) for r in val_t + para_v]

    val_para = [with_assumptions(r, dictionary, ref_now) for r in held]

    stats["golden_twin_hits"] = dict(twin_hits)

    stats["dropped"] = dict(stats["dropped"])

    return {"train": train, "val": val, "val_paraphrase": val_para}, stats


def _context_builder(schema, dictionary, ref_now, rank_tables, render_context, sqlglot_name):

    all_tables = sorted(t.name for t in schema.tables)

    def context_for(rec: dict) -> str:

        ranked = rank_tables(rec["question"], schema, dictionary, RANK_K)

        tables, catalog = pick_context_tables(
            list(rec.get("tables") or []),
            ranked,
            all_tables,
            f"{SEED}:{rec['question']}:{rec['sql']}",
        )

        return render_context(schema, dictionary, ref_now, tables, catalog=catalog)

    return context_for


def _export(args) -> int:

    import psycopg
    from training.data_gen import templates
    from training.data_gen.verify import load_golden_references, make_db_executor

    from t2sql.core.config import REPO_ROOT, Settings
    from t2sql.core.profile import load_profile
    from t2sql.dialects import get_dialect
    from t2sql.retrieval.dictionary import load_dictionary
    from t2sql.validation.verify import tables_in_sql

    settings = Settings.from_env()

    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")

    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)

    dialect = get_dialect(profile.dialect)

    known = set(dictionary.tables)

    guard_kwargs = {
        "dialect": dialect,
        "allowed_tables": known,
        "blocked_columns": dictionary.blocked_columns(),
    }

    shapes, questions = load_golden_references(
        REPO_ROOT / "data" / "eval" / "golden", dialect.sqlglot_name
    )

    with psycopg.connect(settings.ro_dsn) as conn:
        schema = dialect.introspect(conn, profile.schema_name)

        execute = make_db_executor(conn, guard_kwargs)

        verifier, capped = make_verifier(execute, shapes, questions, dialect.sqlglot_name)

        cands = templates.generate_all(schema, dictionary, seed=SEED)

        print(f"{len(cands)} candidates; shape_cap={SHAPE_CAP if capped else 'not supported'}")

        kept = verify_with_progress(cands, verifier)

        before = len(kept)

        kept = stratify(kept, seed=SEED)

        print(f"stratified {before} -> {len(kept)} (max 15% per pattern)")

        records = []

        for cand in kept:
            records.append(
                SimpleNamespace(
                    question=cand.question,
                    sql=cand.sql,
                    pattern=cand.pattern,
                    template=template_key(cand),
                    gold_tables=tables_in_sql(cand.sql, dialect.sqlglot_name, known),
                )
            )

    out = Path(args.export_pool)

    rows = pool_records(records)

    out.parent.mkdir(parents=True, exist_ok=True)

    out.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )

    print(f"wrote {len(rows)} verified records to {out}")

    print("rejected:", dict(verifier.rejected))

    print("shape_cap:", SHAPE_CAP if capped else None)

    return 0


def _assemble(args) -> int:

    import psycopg
    from training.data_gen.schema_aug import augment_rows

    from t2sql.core.config import REPO_ROOT, Settings
    from t2sql.core.profile import load_profile
    from t2sql.dialects import get_dialect
    from t2sql.retrieval.bm25 import rank_tables
    from t2sql.retrieval.context import render_context
    from t2sql.retrieval.dictionary import load_dictionary

    settings = Settings.from_env()

    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")

    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)

    dialect = get_dialect(profile.dialect)

    inputs: dict = {}

    def load(name: str, path: str | None) -> list[dict]:

        if not path:
            inputs[name] = {"path": None, "present": False}

            return []

        p = Path(path)

        if not p.exists():
            inputs[name] = {"path": str(p), "present": False}

            return []

        inputs[name] = {"path": str(p), "present": True, "sha256": sha256_file(p)}

        return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line]

    pool = load("pool", args.pool)

    verbalized = load("verbalized", args.verbalized)

    repair = []

    if args.repair:
        p = Path(args.repair)

        if p.exists():
            inputs["repair"] = {"path": str(p), "present": True, "sha256": sha256_file(p)}

            repair = load_extra(p)

        else:
            inputs["repair"] = {"path": str(p), "present": False}

    abstain = []

    if args.abstain:
        p = Path(args.abstain)

        if p.exists() and args.with_abstain:
            inputs["abstain"] = {"path": str(p), "present": True, "sha256": sha256_file(p)}

            abstain = load_extra(p)

        else:
            inputs["abstain"] = {"path": str(p), "present": p.exists(), "used": args.with_abstain}

    with psycopg.connect(settings.ro_dsn) as conn:
        schema = dialect.introspect(conn, profile.schema_name)

    context_for = _context_builder(
        schema, dictionary, settings.ref_now, rank_tables, render_context, dialect.sqlglot_name
    )

    def shuffle_fn(rows, fraction):

        return augment_rows(
            rows,
            schema,
            dictionary,
            settings.ref_now,
            seed=SEED,
            fraction=fraction,
            sqlglot_dialect=dialect.sqlglot_name,
        )

    if args.arm == "B1":
        return _assemble_b1(
            args,
            pool,
            verbalized,
            repair,
            context_for,
            shuffle_fn,
            dictionary,
            settings,
            dialect,
            inputs,
        )

    if args.arm:
        return _assemble_arm(
            args,
            pool,
            verbalized,
            repair,
            abstain,
            context_for,
            shuffle_fn,
            dictionary,
            settings,
            dialect,
            inputs,
        )

    files, stats = assemble(
        pool,
        verbalized,
        repair,
        abstain,
        context_for=context_for,
        shuffle_fn=shuffle_fn,
        dictionary=dictionary,
        ref_now=settings.ref_now,
        seed=SEED,
        with_abstain=args.with_abstain,
        sqlglot_name=dialect.sqlglot_name,
    )

    add_curves(files, SEED)

    out_dir = Path(args.out_dir)

    hashes = {name: write_jsonl(rows, out_dir / f"{name}.jsonl") for name, rows in files.items()}

    manifest = build_manifest(files, hashes, SEED, inputs=inputs, stats=stats, shape_cap=SHAPE_CAP)

    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    for name, rows in files.items():
        print(f"{name}: {len(rows)} rows")

    print("stats:", json.dumps(stats))

    return 0


def _gate_functions():
    """(gate_reject, definition_reject) from training.data_gen.gates, or (None, None)."""

    try:
        from training.data_gen.gates import definition_reject, gate_reject

    except ImportError:
        return None, None

    return gate_reject, definition_reject


def _assemble_b1(
    args, pool, verbalized, repair, context_for, shuffle_fn, dictionary, settings, dialect, inputs
) -> int:

    gate_reject, definition_reject = _gate_functions()

    golden = golden_norms(dialect.sqlglot_name)

    files, stats = assemble_b1(
        pool,
        verbalized,
        repair,
        context_for=context_for,
        shuffle_fn=shuffle_fn,
        dictionary=dictionary,
        ref_now=settings.ref_now,
        golden=golden,
        sqlglot_name=dialect.sqlglot_name,
        gate_reject=gate_reject,
        definition_reject=definition_reject,
        seed=SEED,
        idiom_share=(B1_IDIOM_SHARE if args.b1_idiom_share is None else args.b1_idiom_share),
    )

    add_curves(files, SEED)

    out_dir = Path(args.arm_dir) if args.arm_dir else Path(args.out_dir) / "arms" / "B1"

    hashes = {name: write_jsonl(rows, out_dir / f"{name}.jsonl") for name, rows in files.items()}

    manifest = build_manifest(files, hashes, SEED, inputs=inputs, stats=stats, shape_cap=SHAPE_CAP)

    manifest["arm"] = "B1"

    manifest["plan"] = "docs/audit/08-training-plan.md section 2"

    manifest["b1"] = b1_breakdown(files, dialect.sqlglot_name)

    manifest["golden_items_checked"] = len(golden)

    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    for name, rows in files.items():
        print(f"B1 {name}: {len(rows)} rows")

    print("stats:", json.dumps(stats, default=str))

    print(f"wrote {out_dir}")

    return 0


def b1_breakdown(files: dict[str, list[dict]], sqlglot_name: str | None) -> dict:
    """Counts per shape bucket, pattern, template and SQL (train rows), for the manifest."""

    train = files["train"]

    sqls = Counter(norm_sql(_sql_of(r), sqlglot_name) for r in train)

    skeletons = Counter(b1_skeleton(_sql_of(r), sqlglot_name) for r in train)

    return {
        "per_bucket": dict(Counter(shape_bucket(_sql_of(r), sqlglot_name) for r in train)),
        "per_pattern": dict(Counter(r["meta"]["pattern"] for r in train)),
        "per_template": dict(Counter(r["meta"]["template"] for r in train)),
        "rows_per_sql_histogram": dict(Counter(sqls.values())),
        "distinct_sql": len(sqls),
        "idiom_rows": sum(is_idiom(_sql_of(r), sqlglot_name) for r in train),
        "distinct_skeletons": len(skeletons),
        "largest_skeleton_rows": max(skeletons.values(), default=0),
    }


def _assemble_arm(
    args,
    pool,
    verbalized,
    repair,
    abstain,
    context_for,
    shuffle_fn,
    dictionary,
    settings,
    dialect,
    inputs,
) -> int:

    if args.arm not in ARMS:
        raise SystemExit(f"unknown arm {args.arm!r}; choose from {sorted(ARMS)}")

    files, stats = assemble_arm(
        pool,
        verbalized,
        repair,
        abstain,
        arm=args.arm,
        context_for=context_for,
        shuffle_fn=shuffle_fn,
        dictionary=dictionary,
        ref_now=settings.ref_now,
        seed=SEED,
        with_abstain=args.with_abstain,
        sqlglot_name=dialect.sqlglot_name,
    )

    full = dict(files)

    add_curves(full, SEED)

    out_dir = Path(args.out_dir) / "arms" / args.arm

    hashes = {name: write_jsonl(rows, out_dir / f"{name}.jsonl") for name, rows in full.items()}

    manifest = build_manifest(full, hashes, SEED, inputs=inputs, stats=stats, shape_cap=SHAPE_CAP)

    manifest["arm"] = args.arm

    manifest["kinds"] = list(ARMS[args.arm]["kinds"])

    manifest["note"] = ARMS[args.arm]["note"]

    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    for name, rows in full.items():
        print(f"{args.arm} {name}: {len(rows)} rows")

    print("stats:", json.dumps(stats))

    return 0


# ---------------------------------------------------------------- selection for verbalization

SELECT_N_SQL = 1100  # distinct SQL to verbalize (about 10% above the B1 need; gates drop the rest)

SELECT_CHUNK = 200  # SQL per chunk file (GPU job size on the laptop)

SELECT_SKELETON_SQL = B1_SKELETON_CAP // 2  # 2 rows per SQL, so 12 rows = 6 SQL per skeleton

SELECT_TEMPLATE_SQL = B1_SINGLE_TEMPLATE_CAP // 2  # 25 rows = 12 SQL per single-table template


def select_for_verbalize(
    pool: list[dict],
    *,
    n_sql: int = SELECT_N_SQL,
    chunk: int = SELECT_CHUNK,
    seed: int = SEED,
    sqlglot_name: str | None,
    golden: list[tuple[str, str]],
    all_tables: set[str],
) -> tuple[list[dict], dict]:
    """Pick distinct SQL to verbalize, stratified by shape bucket and chunked for the GPU.



    Each selected record is the pool record plus `bucket`, `skeleton_id` and `phase` (chunk name).

    Chunks are stratified: the record order is a seeded merge across buckets, so any prefix of

    chunks has the bucket mix of the whole selection. Caps follow the B1 caps, scaled to SQL.

    """

    rng = random.Random(f"select_verbalize:{seed}")

    seen: set[str] = set()

    by_bucket: dict[str, list[dict]] = {b: [] for b in B1_SHAPE_SHARES}

    dropped: Counter = Counter()

    for row in pool:
        sql = str(row.get("sql") or "")

        norm = norm_sql(sql, sqlglot_name)

        if norm in seen:
            dropped["duplicate_sql"] += 1

            continue

        seen.add(norm)

        if golden_twin(norm, golden) is not None:
            dropped["golden_twin"] += 1

            continue

        bucket = shape_bucket(sql, sqlglot_name)

        if bucket not in by_bucket:
            dropped["unparsed"] += 1

            continue

        skel = b1_skeleton(sql, sqlglot_name)

        by_bucket[bucket].append(
            {
                **row,
                "bucket": bucket,
                "skeleton_id": "|".join(
                    [",".join(skel[0]), str(skel[1]), ",".join(map(str, map(int, skel[2])))]
                ),
                "_idiom": is_idiom(sql, sqlglot_name),
                "_single": bucket == "single",
            }
        )

    picked: dict[str, list[dict]] = {}

    for bucket, share in B1_SHAPE_SHARES.items():
        want = round(share * n_sql)

        cands = by_bucket[bucket]

        rng.shuffle(cands)

        skel_used: Counter = Counter()

        tmpl_used: Counter = Counter()

        idiom_used = 0

        out: list[dict] = []

        for c in cands:
            if len(out) >= want:
                break

            if c["_idiom"] and idiom_used >= int(B1_IDIOM_SHARE * want):
                continue

            if skel_used[c["skeleton_id"]] >= SELECT_SKELETON_SQL:
                continue

            tkey = str(c.get("template", ""))

            if c["_single"] and tmpl_used[tkey] >= SELECT_TEMPLATE_SQL:
                continue

            skel_used[c["skeleton_id"]] += 1

            tmpl_used[tkey] += 1

            idiom_used += int(c["_idiom"])

            out.append(c)

        picked[bucket] = out

    # Tables: every table in the dictionary must appear; add one SQL per missing table if needed.

    covered = {t for rows in picked.values() for c in rows for t in c.get("tables", [])}

    for table in sorted(all_tables - covered):
        for bucket in B1_SHAPE_SHARES:
            hit = next(
                (
                    c
                    for c in by_bucket[bucket]
                    if table in c.get("tables", []) and c not in picked[bucket]
                ),
                None,
            )

            if hit is not None:
                picked[bucket].append(hit)

                covered |= set(hit.get("tables", []))

                break

    # Stratified chunk order: each bucket spreads evenly over the sequence.

    ordered: list[tuple[float, int, int, dict]] = []

    for b_index, bucket in enumerate(B1_SHAPE_SHARES):
        rows = picked[bucket]

        for rank, c in enumerate(rows):
            ordered.append(((rank + 0.5) / max(len(rows), 1), b_index, rank, c))

    ordered.sort(key=lambda t: (t[0], t[1], t[2]))

    records = []

    for index, (_pos, _b, _rank, c) in enumerate(ordered):
        rec = {k: v for k, v in c.items() if not k.startswith("_")}

        rec["phase"] = f"chunk_{index // chunk:02d}"

        records.append(rec)

    tables_in_dict = len(all_tables)

    order_n = re.compile("ORDER BY n(?![A-Za-z_])")
    alias_n = re.compile(" AS n(?![A-Za-z_])")
    report = {
        "selected_sql": len(records),
        "requested": n_sql,
        "per_bucket": {b: len(picked[b]) for b in B1_SHAPE_SHARES},
        "tables_covered": len(covered & all_tables),
        "tables_in_dictionary": tables_in_dict,
        "distinct_skeletons": len({r["skeleton_id"] for r in records}),
        "largest_skeleton_sql": max(Counter(r["skeleton_id"] for r in records).values(), default=0),
        "idiom_share": round(
            sum(c["_idiom"] for rows in picked.values() for c in rows) / max(len(records), 1), 3
        ),
        "alias_n_share": round(
            sum(bool(alias_n.search(r["sql"])) for r in records) / max(len(records), 1), 3
        ),
        "order_by_n_share": round(
            sum(bool(order_n.search(r["sql"])) for r in records) / max(len(records), 1), 3
        ),
        "chunks": len({r["phase"] for r in records}),
        "dropped": dict(dropped),
    }

    return records, report


def _select_cli(args) -> int:
    """Write the verbalization selection: one combined file plus chunk files of --chunk-size."""
    from t2sql.core.config import REPO_ROOT
    from t2sql.core.profile import load_profile
    from t2sql.retrieval.dictionary import load_dictionary

    profile = load_profile(REPO_ROOT / "data" / "profiles" / "saas.yaml")
    dictionary = load_dictionary(REPO_ROOT / profile.dictionary)
    sqlglot_name = profile_sqlglot_name()
    pool = [json.loads(line) for line in Path(args.pool).read_text(encoding="utf-8").splitlines()]
    records, report = select_for_verbalize(
        pool,
        n_sql=args.select_for_verbalize,
        chunk=args.chunk_size,
        seed=SEED,
        sqlglot_name=sqlglot_name,
        golden=golden_norms(sqlglot_name),
        all_tables=set(dictionary.tables),
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    write_jsonl(records, out)
    chunks = sorted({r["phase"] for r in records})
    for phase in chunks:
        part = [r for r in records if r["phase"] == phase]
        path = out.with_name(f"{out.stem}_{int(phase.split('_')[1]):02d}{out.suffix}")
        write_jsonl(part, path)
        print(f"wrote {len(part)} SQL to {path}")
    print(f"wrote {len(records)} SQL to {out}")
    print("selection:", json.dumps(report, indent=2))
    return 0


def main() -> int:

    from t2sql.core.config import REPO_ROOT

    parser = argparse.ArgumentParser()

    parser.add_argument("--export-pool", help="write verified pool records (slow, needs DB)")

    parser.add_argument("--assemble", action="store_true", help="build v3 rows from the pool")

    parser.add_argument("--pool", default=str(REPO_ROOT / "data" / "training" / "pool.jsonl"))

    parser.add_argument("--verbalized", help="qfilter output: data/training/verbalized_kept.jsonl")

    parser.add_argument("--repair", help="repair rows JSONL")

    parser.add_argument("--abstain", help="abstain rows JSONL (used only with --with-abstain)")

    parser.add_argument("--with-abstain", action="store_true")

    parser.add_argument(
        "--select-for-verbalize",
        nargs="?",
        const=SELECT_N_SQL,
        type=int,
        help="write distinct SQL to verbalize (default N=1100) with chunk files; needs --pool",
    )
    parser.add_argument("--chunk-size", type=int, default=SELECT_CHUNK)
    parser.add_argument("--out", help="selection output (chunks: <stem>_00.jsonl ...)")
    parser.add_argument("--arm", help="arm name A1-A4 or B1: writes data/training/arms/NAME/")

    parser.add_argument(
        "--out-dir", default=str(REPO_ROOT / "data" / "training"), help="directory for outputs"
    )

    parser.add_argument(
        "--arm-dir", help="B1 only: write the arm straight into this folder (dry runs)"
    )

    parser.add_argument(
        "--b1-idiom-share",
        type=float,
        help="B1 diagnostic only: override the idiom cap (default 0.25; 1.0 = no cap)",
    )

    args = parser.parse_args()

    if args.select_for_verbalize is not None:
        if not args.out:
            parser.error("--select-for-verbalize needs --out")
        return _select_cli(args)
    if args.export_pool:
        return _export(args)

    if args.assemble:
        return _assemble(args)

    parser.error("choose --export-pool PATH or --assemble")

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
