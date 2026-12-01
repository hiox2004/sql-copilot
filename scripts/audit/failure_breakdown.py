"""Join wrong dev answers from a run with self-consistency results (audit helper)."""
import json
import sys
from pathlib import Path

from t2sql.validation.golden import load_all_golden

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    run = json.loads((ROOT / "eval/results/rag_b1_hybrid_ex3.json").read_text(encoding="utf-8"))
    cons = json.loads((ROOT / "eval/results/consistency_s1.json").read_text(encoding="utf-8"))
    cons_by_id = {c["id"]: c for c in cons["items"]}
    gold = {}
    for g in load_all_golden(ROOT / "data/eval/golden"):
        gold[g.id] = g
    rows = []
    for it in run["items"]:
        if it.get("match"):
            continue
        c = cons_by_id.get(it["id"], {})
        gi = gold.get(it["id"])
        rows.append({
            "id": it["id"],
            "difficulty": it["difficulty"],
            "pred_sql": it.get("sql", ""),
            "status": it.get("stage", ""),
            "error": it.get("error_text", "") or it.get("first_error", ""),
            "agreement": c.get("agreement"),
            "agreement_hits": c.get("agreement_hits"),
            "n_answers": c.get("n_answers"),
            "gold_sql": getattr(gi, "sql", None) if gi else None,
        })
    json.dump(rows, sys.stdout, indent=1)


if __name__ == "__main__":
    main()
