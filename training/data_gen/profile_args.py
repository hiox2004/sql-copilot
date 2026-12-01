"""Pick the database profile for a training-data script (`--profile`, default saas).

A profile (data/profiles/<id>.yaml) says which schema to read, which dictionary to use and what
"today" is (`ref_now`). Training scripts take the date from here, never from a constant, so a
Northwind store uses Northwind's date. Database login still comes from the environment
(.env); the profile is picked with `--profile`.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from t2sql.core.config import DEFAULT_PROFILE_ID, PROFILE_ID_PATTERN, REPO_ROOT
from t2sql.core.profile import Profile, load_profile

PROFILES_DIR = REPO_ROOT / "data" / "profiles"


@dataclass(frozen=True)
class ActiveProfile:
    id: str
    profile: Profile
    dictionary_path: Path
    ref_now: datetime

    @property
    def is_default(self) -> bool:
        return self.id == DEFAULT_PROFILE_ID


def add_profile_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--profile",
        default=DEFAULT_PROFILE_ID,
        help=f"database profile id: data/profiles/<id>.yaml (default {DEFAULT_PROFILE_ID})",
    )


def load_active_profile(profile_id: str = DEFAULT_PROFILE_ID) -> ActiveProfile:
    """The profile for `profile_id`. Fails with the list of known profiles if it does not exist."""
    if not PROFILE_ID_PATTERN.fullmatch(profile_id):
        raise ValueError(
            f"profile id must be lower-case letters, digits or underscores: {profile_id!r}"
        )
    path = PROFILES_DIR / f"{profile_id}.yaml"
    if not path.is_file():
        known = sorted(p.stem for p in PROFILES_DIR.glob("*.yaml"))
        raise ValueError(f"no profile {profile_id!r} ({path}); known: {', '.join(known) or 'none'}")
    profile = load_profile(path)
    return ActiveProfile(
        id=profile_id,
        profile=profile,
        dictionary_path=REPO_ROOT / profile.dictionary,
        ref_now=profile.ref_now,
    )


def pinned_now_text(ref_now: datetime) -> str:
    """'2026-11-05 12:00 UTC': the reference time as written in prompts and facts."""
    return ref_now.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def pinned_now_sql(ref_now: datetime) -> str:
    """'2026-11-05 12:00:00+00': the reference time as a SQL timestamp literal body."""
    return ref_now.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S+00")
