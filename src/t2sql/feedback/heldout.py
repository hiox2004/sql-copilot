"""Which frozen held-out gold each profile's feedback is checked against. One place, no fallback.

Promoted feedback must never reproduce an answer from a held-out set. The check is the same for
every profile (`promote()` rules 6): a question equal to a gold question, or SQL at 0.85+ similarity
to gold SQL, is refused. This module only says WHICH gold files apply to a profile.

A profile that is not in HELD_OUT_GOLD_DIRS has no known held-out gold, so its feedback is refused
(fail closed). Add a profile here in the same change that adds its gold set.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from t2sql.core.config import REPO_ROOT
from t2sql.validation.golden import GoldenItem, load_all_golden

# profile id -> directories (relative to the repo root) of its frozen gold YAML files.
# saas and saas_sem share one database. Their held-out gold is the golden set plus the hard set
# (data/eval/hard, frozen in entry 035). The hard set is a leak guard here only: it is never
# used to score feedback.
HELD_OUT_GOLD_DIRS: Mapping[str, tuple[str, ...]] = {
    "saas": ("data/eval/golden", "data/eval/hard"),
    "saas_sem": ("data/eval/golden", "data/eval/hard"),
    "northwind": ("data/eval/northwind",),
}


def heldout_gold_for(
    profile_id: str,
    *,
    root: Path = REPO_ROOT,
    mapping: Mapping[str, tuple[str, ...]] = HELD_OUT_GOLD_DIRS,
) -> list[GoldenItem] | None:
    """Gold items for `profile_id`, or None when no held-out source is configured for it.

    The caller must refuse the group on None. The items are for comparison only: never print them.
    """
    rels = mapping.get(profile_id)
    if not rels:
        return None
    items: list[GoldenItem] = []
    for rel in rels:
        directory = root / rel
        if not directory.is_dir():
            raise FileNotFoundError(
                f"held-out gold directory for profile {profile_id!r} is missing"
            )
        items.extend(load_all_golden(directory))
    return items
