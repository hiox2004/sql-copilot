"""One place for settings that come from the environment (.env).

Everything environment-specific (database login, model server URL, the pinned "today") is read
here, once. Other modules receive a `Settings` object instead of calling os.environ themselves.
"""

import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from psycopg.conninfo import make_conninfo

REPO_ROOT = Path(__file__).resolve().parents[3]

# Which database profile the API serves: data/profiles/<PROFILE_ID>.yaml (default: the raw saas).
DEFAULT_PROFILE_ID = "saas"
PROFILE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")  # also blocks path tricks like "../x"

# The pinned "today" for seeds, checks and prompts. Keep in sync with REF_NOW in
# infra/postgres/init/02_load_schema.sh (a unit test enforces this).
DEFAULT_REF_NOW = "2026-11-05 12:00:00+00"

# Few-shot examples. Literals, not imports: core must not depend on generation/retrieval.
# Unit tests assert these equal prompt.MAX_EXAMPLES and examples_v2.SELECTORS.
EXAMPLES_MAX_K = 3
EXAMPLE_SELECTORS = ("lexical", "tables", "mmr", "shape", "hybrid")
DEFAULT_EXAMPLES_STORE = "data/training/examples_b1.jsonl"  # relative to REPO_ROOT (gitignored)
DEFAULT_FEEDBACK_PATH = "data/feedback/feedback.jsonl"  # relative to REPO_ROOT (gitignored)

# Trust layer: extra sampled answers per question (0 disables the agreement check).
TRUST_MAX_SAMPLES = 4  # the model server runs 4 slots; the pipeline never asks for more
TRUST_DEFAULT_TEMPERATURE = 0.7


def _path_from_env(value: str) -> Path:
    """A path from the environment; relative paths resolve from the repo root."""
    path = Path(value.strip())
    return path if path.is_absolute() else REPO_ROOT / path


def _paths_from_env(value: str) -> tuple[Path, ...]:
    """A comma-separated list of paths. Blank entries are ignored; the list may not end up empty."""
    paths = tuple(_path_from_env(part) for part in value.split(",") if part.strip())
    if not paths:
        raise ValueError("EXAMPLES_STORE must name at least one file")
    return paths


def _profile_id_from_env(value: str) -> str:
    """A profile id that names an existing data/profiles/<id>.yaml file. Fails at start-up."""
    profile_id = value.strip()
    profiles_dir = REPO_ROOT / "data" / "profiles"
    if not PROFILE_ID_PATTERN.fullmatch(profile_id):
        raise ValueError(
            f"PROFILE_ID must be a profile name such as {DEFAULT_PROFILE_ID!r} "
            f"(lower case letters, digits and underscores), got {value!r}"
        )
    if not (profiles_dir / f"{profile_id}.yaml").is_file():
        known = sorted(p.stem for p in profiles_dir.glob("*.yaml"))
        raise ValueError(
            f"PROFILE_ID={profile_id!r} has no profile file {profiles_dir / profile_id}.yaml; "
            f"available profiles: {', '.join(known) or 'none'}"
        )
    return profile_id


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    ro_user: str
    ro_password: str
    admin_user: str
    admin_password: str
    llm_base_url: str
    ref_now: datetime
    llm_read_timeout_s: float = 60.0  # max silence from the model server while it answers
    llm_context_tokens: int = 4096  # the model server's -c (prompt + reply) budget
    examples_k: int = 3  # retrieved few-shot examples per question; 0 disables
    # One or more few-shot stores, loaded in order and concatenated (EXAMPLES_STORE, commas).
    examples_stores: tuple[Path, ...] = (REPO_ROOT / DEFAULT_EXAMPLES_STORE,)
    examples_selector: str = "hybrid"  # one of EXAMPLE_SELECTORS
    trust_samples: int = 0  # extra sampled answers for the agreement check; 0 disables it
    trust_temperature: float = TRUST_DEFAULT_TEMPERATURE  # temperature of those samples
    feedback_path: Path = REPO_ROOT / DEFAULT_FEEDBACK_PATH  # append-only thumbs log
    profile_id: str = DEFAULT_PROFILE_ID  # which data/profiles/<id>.yaml the API serves

    @property
    def profile_path(self) -> Path:
        return REPO_ROOT / "data" / "profiles" / f"{self.profile_id}.yaml"

    @classmethod
    def from_env(cls, env_file: Path | None = REPO_ROOT / ".env") -> "Settings":
        """Read settings from the process environment, loading `.env` first if it exists."""
        if env_file is not None:
            load_dotenv(env_file)
        env = os.environ
        # POSTGRES_* / COPILOT_RO_* are the names the official Docker image and our compose file
        # dictate; this is the one place outside dialects/ that is allowed to know them.
        ref_now = datetime.fromisoformat(env.get("REF_NOW", DEFAULT_REF_NOW))
        if ref_now.tzinfo is None:
            raise ValueError(f"REF_NOW must include a timezone, got {ref_now.isoformat()!r}")
        read_timeout = float(env.get("LLM_READ_TIMEOUT_S", "60"))
        if not 0 < read_timeout <= 600:
            raise ValueError(f"LLM_READ_TIMEOUT_S must be in (0, 600], got {read_timeout}")
        context_tokens = int(env.get("LLM_CONTEXT_TOKENS", "4096"))
        if not 256 <= context_tokens <= 131072:
            raise ValueError(f"LLM_CONTEXT_TOKENS must be in [256, 131072], got {context_tokens}")
        examples_k = int(env.get("EXAMPLES_K", "3"))
        if not 0 <= examples_k <= EXAMPLES_MAX_K:
            raise ValueError(f"EXAMPLES_K must be in [0, {EXAMPLES_MAX_K}], got {examples_k}")
        selector = env.get("EXAMPLES_SELECTOR", "hybrid")
        if selector not in EXAMPLE_SELECTORS:
            raise ValueError(
                f"EXAMPLES_SELECTOR must be one of {EXAMPLE_SELECTORS}, got {selector!r}"
            )
        store_paths = _paths_from_env(env.get("EXAMPLES_STORE", DEFAULT_EXAMPLES_STORE))
        trust_samples = int(env.get("TRUST_SAMPLES", "0"))
        if not 0 <= trust_samples <= TRUST_MAX_SAMPLES:
            raise ValueError(
                f"TRUST_SAMPLES must be in [0, {TRUST_MAX_SAMPLES}], got {trust_samples}"
            )
        trust_temperature = float(env.get("TRUST_TEMPERATURE", str(TRUST_DEFAULT_TEMPERATURE)))
        if not 0.0 <= trust_temperature <= 2.0:
            raise ValueError(f"TRUST_TEMPERATURE must be in [0, 2], got {trust_temperature}")
        feedback_path = _path_from_env(env.get("FEEDBACK_PATH", DEFAULT_FEEDBACK_PATH))
        # A blank PROFILE_ID= line means "not set", so the default applies.
        profile_id = _profile_id_from_env(env.get("PROFILE_ID", "").strip() or DEFAULT_PROFILE_ID)
        return cls(
            # 127.0.0.1, not "localhost": on Windows "localhost" tries IPv6 first and hangs,
            # while Docker publishes the port on IPv4 only.
            db_host=env.get("DB_HOST", "127.0.0.1"),
            db_port=int(env.get("POSTGRES_PORT", "5432")),
            db_name=env.get("POSTGRES_DB", "saas"),
            ro_user=env.get("COPILOT_RO_USER", "copilot_ro"),
            ro_password=env.get("COPILOT_RO_PASSWORD", ""),
            admin_user=env.get("POSTGRES_USER", "admin"),
            admin_password=env.get("POSTGRES_PASSWORD", ""),
            llm_base_url=env.get("LLM_BASE_URL", "http://127.0.0.1:8080/v1"),
            ref_now=ref_now,
            llm_read_timeout_s=read_timeout,
            llm_context_tokens=context_tokens,
            examples_k=examples_k,
            examples_stores=store_paths,
            examples_selector=selector,
            trust_samples=trust_samples,
            trust_temperature=trust_temperature,
            feedback_path=feedback_path,
            profile_id=profile_id,
        )

    def _dsn(self, user: str, password: str) -> str:
        # make_conninfo quotes values, so a password with spaces or quotes cannot break the string.
        return make_conninfo(
            host=self.db_host,
            port=self.db_port,
            dbname=self.db_name,
            user=user,
            password=password,
            connect_timeout=5,  # fail fast instead of hanging when the database is down
        )

    @property
    def ro_dsn(self) -> str:
        """Connection string for the read-only role: what the copilot uses at run time."""
        return self._dsn(self.ro_user, self.ro_password)

    @property
    def admin_dsn(self) -> str:
        """Admin login. Only for setup tasks, never for running generated SQL."""
        return self._dsn(self.admin_user, self.admin_password)
