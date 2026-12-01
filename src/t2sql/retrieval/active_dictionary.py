"""The data dictionary of the database this process serves (the active profile).

Checkers that take an optional `dictionary` use this when the caller passes None, so old call
sites keep working and still get the rules of the database they run against. A dictionary with
no `checks:` section makes those checkers silent, which is the intended behaviour for a new
database until its checks are written.

The profile comes from `Settings.profile_id` (PROFILE_ID in .env, default: saas).
"""

from __future__ import annotations

from functools import lru_cache

from t2sql.core.config import REPO_ROOT, Settings
from t2sql.core.dictionary_models import Dictionary
from t2sql.core.profile import load_profile
from t2sql.retrieval.dictionary import load_dictionary


@lru_cache(maxsize=1)
def active_dictionary() -> Dictionary:
    """The dictionary named by the active profile. Loaded once per process."""
    profile = load_profile(Settings.from_env(env_file=None).profile_path)
    return load_dictionary(REPO_ROOT / profile.dictionary)


def resolve_dictionary(dictionary: Dictionary | None) -> Dictionary:
    """The dictionary given, or the active profile's one when None is passed."""
    return active_dictionary() if dictionary is None else dictionary
