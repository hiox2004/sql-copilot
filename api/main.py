"""FastAPI service: one plain-English question in, one guarded answer out.

This module only wires HTTP to `t2sql.graph.pipeline.answer_question`. All safety (Guard, EXPLAIN,
read-only role, timeout) happens inside the pipeline. Run it with:

    uvicorn api.main:app --port 8000

The one database connection is shared by all requests, so requests are served one at a time
(a lock). That is fine for a single-user laptop demo; a pool would come later.
"""

import logging
import re
import threading
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Annotated, Literal

import httpx
import psycopg
import sqlglot
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StringConstraints
from sqlglot import exp
from sqlglot.errors import SqlglotError

from api.pending import PendingAnswer, PendingStore
from api.serialize import answer_to_json
from t2sql.core.config import REPO_ROOT, Settings
from t2sql.core.dictionary_models import Dictionary
from t2sql.core.profile import load_profile
from t2sql.core.schema_models import SchemaInfo
from t2sql.dialects import get_dialect
from t2sql.dialects.base import Dialect
from t2sql.feedback.store import (
    MAX_COMMENT_CHARS,
    MAX_QUESTION_CHARS,
    MAX_SQL_CHARS,
    FeedbackError,
    append_feedback,
    make_record,
)
from t2sql.generation.client import (
    Completion,
    ModelServerError,
    ModelTruncatedError,
    chat,
)
from t2sql.graph.pipeline import PromptTooLarge, SampleFn, answer_question
from t2sql.graph.trust_step import answer_flags, checking_reasons, trust_for_answer
from t2sql.retrieval.dictionary import load_dictionary
from t2sql.retrieval.example_service import ExampleService, load_example_service

Ask = Callable[[list[dict[str, str]]], Completion]
MODEL_CHECK_TIMEOUT_S = 2.0
log = logging.getLogger("api")

MSG_NO_MODEL = "The language model server is not reachable. Start it and try again."
MSG_INTERNAL = "Something went wrong on the server. Try again."
MSG_PII = "The result contained a personal-data column and was withheld."
MSG_NO_DB = "The database is not reachable. Start it and try again."
MSG_TRUNCATED = "The model's answer was cut off before it finished. Try a shorter question."
MSG_TOO_LARGE = "The question is too long for the model's context window. Ask a shorter question."
MSG_UNKNOWN_ANSWER = "That answer is no longer available. Ask the question again."
MSG_BUSY = "The copilot is busy answering another question. Try again in a few seconds."
MSG_FEEDBACK_REFUSED = (
    "The feedback was refused: a field is empty, too long, or the verdict is unknown."
)
MSG_FEEDBACK_BUSY = "The feedback log is busy. Try again in a few seconds."
LOCK_WAIT_S = 5.0  # start-up, shutdown and trust runs: a waiter gets 503 "busy" after this
# A question waits this long for the lock. It must cover one trust run (the samples hold the lock
# for their whole run), so a question sent during a run is answered once the run ends.
ASK_WAIT_S = 30.0
# Error text from the database can echo values (psycopg puts them in the first line).
_EMAIL_VALUE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_LONG_DIGITS = re.compile(r"\d{7,}")  # phone, card or account numbers
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
MSG_PII_ERROR = "The database error named a personal-data column or value, so it was withheld."


class AskBody(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]


class FeedbackBody(BaseModel):
    """Thumbs up or down on one answer. Sizes match t2sql.feedback.store (refused, not cut)."""

    question: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_QUESTION_CHARS),
    ]
    sql: Annotated[str, StringConstraints(min_length=1, max_length=MAX_SQL_CHARS)]
    verdict: Literal["up", "down"]
    corrected_sql: Annotated[str | None, StringConstraints(max_length=MAX_SQL_CHARS)] = None
    comment: Annotated[str | None, StringConstraints(max_length=MAX_COMMENT_CHARS)] = None


class CopilotBusy(Exception):
    """Another question holds the lock and did not finish within LOCK_WAIT_S."""


class Copilot:
    """What one API process holds: profile, dictionary, dialect, and ONE read-only connection."""

    def __init__(
        self,
        settings: Settings,
        ask: Ask,
        examples: ExampleService | None = None,
        sample: SampleFn | None = None,
        pending: PendingStore | None = None,
        ask_wait_s: float = ASK_WAIT_S,
    ) -> None:
        self.settings = settings
        self.ask = ask
        self.ask_wait_s = ask_wait_s
        # Trust samples use the trust temperature, so they are never the greedy answer repeated.
        self.sample: SampleFn = sample or (
            lambda msgs, temperature: chat(
                settings.llm_base_url,
                msgs,
                temperature=temperature,
                timeout_s=settings.llm_read_timeout_s,
            )
        )
        # PROFILE_ID picks the profile (default saas); the dictionary and schema follow from it.
        self.profile = load_profile(settings.profile_path)
        self.dictionary: Dictionary = load_dictionary(REPO_ROOT / self.profile.dictionary)
        self.dialect: Dialect = get_dialect(self.profile.dialect)
        # Loaded once at start-up; None means "no examples" (tests may pass their own service).
        if examples is None:
            examples = load_example_service(
                paths=settings.examples_stores,
                k=settings.examples_k,
                selector=settings.examples_selector,
                golden_dir=REPO_ROOT / "data" / "eval" / "golden",
                pii_names={c.lower() for _, c in self.dictionary.blocked_columns()},
            )
        self.examples: ExampleService = examples
        self.lock = threading.Lock()
        # Answers waiting for POST /trust. Server side only: the client never sends SQL back.
        self.pending: PendingStore = pending if pending is not None else PendingStore()
        self._conn: psycopg.Connection | None = None
        self._schema: SchemaInfo | None = None

    def _open(self) -> psycopg.Connection:
        """Return the shared connection, (re)connecting and loading the schema when needed."""
        if self._conn is None or self._conn.closed:
            self._conn = psycopg.connect(self.settings.ro_dsn)
        if self._schema is None:
            self._schema = self.dialect.introspect(
                self._conn, self.profile.schema_name, include_views=self.profile.include_views
            )
        return self._conn

    def _drop(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except psycopg.Error:
                pass
        self._conn = None

    def startup(self) -> None:
        """Connect once at start-up. If the database is down the API still starts; /ask retries."""
        if not self.lock.acquire(timeout=LOCK_WAIT_S):
            log.warning("start-up skipped the database connect: another request holds the lock")
            return
        try:
            self._open()
        except psycopg.Error as exc:
            log.warning(
                "database not reachable at start-up (%s); will retry", exc.__class__.__name__
            )
            self._drop()
        finally:
            self.lock.release()

    def shutdown(self) -> None:
        # Never wait longer than LOCK_WAIT_S: a question still running must not block exit.
        if not self.lock.acquire(timeout=LOCK_WAIT_S):
            log.warning("shutdown did not wait for a running question; exiting without closing")
            return  # never close a connection another thread is using
        try:
            self._drop()
        finally:
            self.lock.release()

    def db_ok(self) -> bool:
        """Health probe on its own short connection, so it never waits for a running question."""
        try:
            with psycopg.connect(self.settings.ro_dsn) as conn:
                conn.execute("SELECT 1")
            return True
        except psycopg.Error:
            return False

    def answer(self, question: str) -> dict:
        """The greedy answer as JSON. With trust sampling on, a successful answer is stored
        (server side) with state 'checking' and an `answer_id`; POST /trust runs the samples."""
        # Wait at most ask_wait_s for the lock, so a hung model server cannot queue requests
        # forever. The release is in `finally`, so an exception (or a timeout) never leaves it held.
        if not self.lock.acquire(timeout=self.ask_wait_s):
            raise CopilotBusy()
        try:
            # One reconnect: a dropped connection (server restart, idle timeout) should not fail
            # the request. The second failure is raised to the endpoint, which returns 503.
            for attempt in (1, 2):
                try:
                    conn = self._open()
                    conn.rollback()  # end any transaction left over from an earlier request
                    # The trust samples reuse the exact prompt of the call that made the SQL
                    # (after any repair turns), filled by the pipeline (see finish_trust).
                    final: list[dict[str, str]] = []

                    result = answer_question(
                        question,
                        conn=conn,
                        schema=self._schema,  # type: ignore[arg-type]  # set by _open()
                        dictionary=self.dictionary,
                        dialect=self.dialect,
                        today=self.settings.ref_now,
                        ask=self.ask,
                        example_selector=self.examples.select if self.examples.enabled else None,
                        context_tokens=self.settings.llm_context_tokens,
                        # The agreement run is a second step (POST /trust), so no samples here.
                        trust_samples=0,
                        check_ambiguity=True,
                        refusal_contract=self.settings.refusal_contract,
                        final_messages=final,
                    )
                    pending = None
                    if self.settings.trust_samples > 0 and result.ok and final:
                        flags = answer_flags(
                            result.question, result.sql or "", result.columns, result.rows,
                            self.dialect,
                        )
                        result.trust_state = "checking"
                        result.trust_reasons = checking_reasons(flags)
                        result.agreement = None
                        pending = PendingAnswer(answer=result, messages=list(final), flags=flags)
                    payload = answer_to_json(result)
                    payload["answer_id"] = self.pending.put(pending) if pending else None
                    return payload
                except psycopg.OperationalError:
                    self._drop()
                    if attempt == 2:
                        raise
        finally:
            self.lock.release()
        raise AssertionError("unreachable")  # the loop either returns or raises

    def finish_trust(self, pending: PendingAnswer) -> dict:
        """Run the agreement samples for one stored answer (model and DB work, under the lock).

        A finished run is kept on the entry, so a second POST for the same id returns the same
        result without sampling again. Raises CopilotBusy when the lock is not free in time.
        """
        if not self.lock.acquire(timeout=LOCK_WAIT_S):
            raise CopilotBusy()
        try:
            if pending.result is None:
                for attempt in (1, 2):  # one reconnect, as in answer()
                    try:
                        conn = self._open()
                        conn.rollback()
                        answer = pending.answer
                        pending.result = trust_for_answer(
                            conn,
                            question=answer.question,
                            sql=answer.sql or "",
                            columns=answer.columns,
                            rows=answer.rows,
                            truncated=answer.truncated,
                            flags=pending.flags,
                            messages=pending.messages,
                            sample=self.sample,
                            count=self.settings.trust_samples,
                            temperature=self.settings.trust_temperature,
                            dialect=self.dialect,
                            dictionary=self.dictionary,
                        )
                        break
                    except psycopg.OperationalError:
                        self._drop()
                        if attempt == 2:
                            raise
            return pending.result
        finally:
            self.lock.release()


def _sql_selects_pii(
    sql: str | None, pii_names: set[str], pii_tables: set[str], dialect: Dialect
) -> bool:
    """True when a select list of the SQL would expose a pii column, under any name or form.

    Covered forms: a pii column name anywhere in a select list (aliases and expressions included);
    `*` or `t.*` in a select list (COUNT(*) is fine); a bare table or alias used as a value, such
    as `SELECT u FROM users u` or `row_to_json(u)`, which returns the whole row. Only select lists
    are scanned, so a pii column used just in WHERE is fine. Unparseable SQL fails closed, and so
    does an alias that names two different tables (the scope would be ambiguous).
    The Guard refuses these forms first; this is the second, independent check on the result.
    """
    if not sql:
        return False
    try:
        tree = sqlglot.parse_one(sql, read=dialect.sqlglot_name)
    except SqlglotError:
        return True
    # alias -> tables. One alias reused for two different tables (in different subqueries) makes
    # the scope ambiguous, so the last table must not win: fail closed.
    aliases: dict[str, set[str]] = {}
    for table in tree.find_all(exp.Table):
        aliases.setdefault(table.alias_or_name.lower(), set()).add(table.name.lower())
    if any(len(names) > 1 for names in aliases.values()):
        return True
    for func in tree.find_all(exp.Func):  # XML / record dumps read whole rows: never allowed here
        name = func.name.lower() if isinstance(func, exp.Anonymous) else func.sql_name().lower()
        if name in {"table_to_xml", "schema_to_xml", "query_to_xml", "json_populate_recordset"}:
            return True
    # Names that reach personal data: the pii tables, and WITH names whose body reads one of them.
    pii_reach = set(pii_tables)
    ctes = {cte.alias_or_name.lower(): cte for cte in tree.find_all(exp.CTE)}
    grew = True
    while grew:
        grew = False
        for cte_name, cte in ctes.items():
            if cte_name not in pii_reach and any(
                t.name.lower() in pii_reach for t in cte.find_all(exp.Table)
            ):
                pii_reach.add(cte_name)
                grew = True
    for alias in tree.find_all(exp.TableAlias):  # a column-alias list renames columns by position
        owner_tables = alias.parent.find_all(exp.Table)
        if alias.columns and any(t.name.lower() in pii_reach for t in owner_tables):
            return True
    scope = {alias: next(iter(names)) for alias, names in aliases.items()}
    referenced = set(scope.values())
    pii_tables_here = referenced & pii_tables
    for select in tree.find_all(exp.Select):
        for projection in select.expressions:
            for star in projection.find_all(exp.Star):
                if not isinstance(star.parent, exp.Count) and pii_tables_here:
                    return True  # SELECT * / t.* / row_to_json(t.*) include the pii columns
            for column in projection.find_all(exp.Column):
                if not column.table and scope.get(column.name.lower()) in pii_tables:
                    return True  # a bare table or alias used as a value: the whole row
                if column.name.lower() in pii_names:
                    return True
    return False


def _error_leaks(error: str, pii_names: set[str]) -> bool:
    """True when an error message names a pii column or looks like a pii value (an email address,
    a long digit run). Column names are matched as whole identifiers, so `users.email` counts."""
    if _EMAIL_VALUE.search(error) or _LONG_DIGITS.search(error):
        return True
    return any(word.lower() in pii_names for word in _IDENTIFIER.findall(error))


def _withhold_pii(payload: dict, dictionary: Dictionary, dialect: Dialect) -> dict:
    """Last line of defence at result level: refuse any result whose column is a pii column name,
    or whose select list references a pii column under any name (aliases included). The error
    text is scanned too; a matching error is replaced with a generic message.

    The Guard already blocks PII statically; this catches whatever slips past it.
    """
    pii_names = {c.lower() for _, c in dictionary.blocked_columns()}
    pii_tables = {t.lower() for t, _ in dictionary.blocked_columns()}
    error = payload.get("error")
    if isinstance(error, str) and _error_leaks(error, pii_names):
        payload["error"] = MSG_PII_ERROR
    leaked = any(str(c).lower() in pii_names for c in payload.get("columns") or [])
    if leaked or _sql_selects_pii(payload.get("sql"), pii_names, pii_tables, dialect):
        withheld_trust = {"state": "none", "reasons": [MSG_PII], "agreement": None}
        payload.update(ok=False, columns=[], rows=[], error=MSG_PII, trust=withheld_trust,
                       explanation=[])  # the lines name the pii columns and literals
    return payload


def _model_ok(base_url: str) -> bool:
    """True when the model server answers /models. Never raises: any failure means False."""
    try:
        response = httpx.get(f"{base_url.rstrip('/')}/models", timeout=MODEL_CHECK_TIMEOUT_S)
        return response.status_code == 200
    except Exception:  # noqa: BLE001  # a health check must not crash on any network error
        return False


def create_app(
    ask: Ask | None = None,
    settings: Settings | None = None,
    examples: ExampleService | None = None,
    sample: SampleFn | None = None,
    pending: PendingStore | None = None,
    ask_wait_s: float = ASK_WAIT_S,
) -> FastAPI:
    """Build the app. Tests pass a fake `ask` (and optionally their own example service, trust
    sampler and answer store); production uses the real model server and the stores named by
    EXAMPLES_STORE.
    """
    settings = settings or Settings.from_env()
    default_ask: Ask = lambda msgs: chat(  # noqa: E731  # a named lambda reads better here
        settings.llm_base_url, msgs, timeout_s=settings.llm_read_timeout_s
    )
    copilot = Copilot(settings, ask or default_ask, examples, sample, pending, ask_wait_s)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        copilot.startup()
        yield
        copilot.shutdown()

    app = FastAPI(title="SQL Copilot API", version="0.1.0", lifespan=lifespan)

    @app.middleware("http")
    async def access_log(request: Request, call_next):
        """Log method, path, status and time only: never bodies, questions, headers or DSNs."""
        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            log.info(
                "%s %s -> %s (%.2fs)",
                request.method, request.url.path, status, time.perf_counter() - started,
            )

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception) -> JSONResponse:
        # Log the type only: exception text can carry connection strings or SQL.
        log.error("unhandled %s", exc.__class__.__name__)
        return JSONResponse({"detail": MSG_INTERNAL}, status_code=500)

    @app.get("/health")
    def health() -> dict[str, object]:
        return {
            "status": "ok",
            "db": copilot.db_ok(),
            "model": _model_ok(settings.llm_base_url),
        }

    @app.post("/ask")
    def ask_question(body: AskBody) -> JSONResponse:
        try:
            payload = copilot.answer(body.question)
        except CopilotBusy as exc:
            raise HTTPException(
                status_code=503, detail=MSG_BUSY, headers={"Retry-After": "5"}
            ) from exc
        except PromptTooLarge as exc:
            raise HTTPException(status_code=413, detail=MSG_TOO_LARGE) from exc
        except ModelTruncatedError as exc:  # before ModelServerError: it is a subclass
            raise HTTPException(status_code=502, detail=MSG_TRUNCATED) from exc
        except ModelServerError as exc:
            raise HTTPException(status_code=503, detail=MSG_NO_MODEL) from exc
        except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
            raise HTTPException(status_code=503, detail=MSG_NO_DB) from exc
        payload = _withhold_pii(payload, copilot.dictionary, copilot.dialect)
        answer_id = payload.get("answer_id")
        if answer_id and (payload.get("trust") or {}).get("state") != "checking":
            # Withheld (or nothing to check): the stored answer must never be checked or served.
            copilot.pending.discard(answer_id)
            payload["answer_id"] = None
        return JSONResponse(payload)

    @app.post("/trust/{answer_id}")
    def trust(answer_id: str) -> JSONResponse:
        """Step two of the trust check: run the agreement samples for an answer from /ask.

        The SQL is never taken from the client; only the id is. The trust block goes through the
        same PII withholding as /ask, so a withheld answer comes back with no trust state at all.
        """
        pending = copilot.pending.get(answer_id)
        if pending is None:
            raise HTTPException(status_code=404, detail=MSG_UNKNOWN_ANSWER)
        try:
            verdict = copilot.finish_trust(pending)
        except CopilotBusy as exc:
            raise HTTPException(
                status_code=503, detail=MSG_BUSY, headers={"Retry-After": "5"}
            ) from exc
        except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
            raise HTTPException(status_code=503, detail=MSG_NO_DB) from exc
        answer = replace(
            pending.answer,
            trust_state=verdict["state"],
            trust_reasons=verdict["reasons"],
            agreement=verdict["agreement"],
            sample_seconds=verdict["sample_seconds"],
        )
        payload = _withhold_pii(answer_to_json(answer), copilot.dictionary, copilot.dialect)
        return JSONResponse(
            {
                "answer_id": answer_id,
                "ok": payload["ok"],
                "error": payload["error"],
                "sample_seconds": payload["sample_seconds"],
                "trust": payload["trust"],
            }
        )

    @app.post("/feedback")
    def feedback(body: FeedbackBody) -> dict[str, object]:
        """Record a thumbs up or down. Stored only: nothing is executed, and the text never
        reaches a prompt. Reviewed examples are promoted later by scripts/promote_feedback.py."""
        try:
            # Validate first, so a refused input is 422 and a busy log is 503.
            make_record(
                body.question,
                body.sql,
                body.verdict,
                body.corrected_sql,
                body.comment,
                profile_id=copilot.profile.id,
            )
        except FeedbackError as exc:
            raise HTTPException(status_code=422, detail=MSG_FEEDBACK_REFUSED) from exc
        try:
            record = append_feedback(
                settings.feedback_path,
                body.question,
                body.sql,
                body.verdict,
                body.corrected_sql,
                body.comment,
                profile_id=copilot.profile.id,
            )
        except FeedbackError as exc:  # only the lock can fail after validation
            raise HTTPException(
                status_code=503, detail=MSG_FEEDBACK_BUSY, headers={"Retry-After": "5"}
            ) from exc
        return {"ok": True, "id": record.id}

    return app


app = create_app()
