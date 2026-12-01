"""Talk to the model server over the OpenAI-compatible HTTP API (llama.cpp's llama-server today).

Only the base URL and a model name are needed, so the engine can be swapped (for example for vLLM)
without touching the rest of the code. Standard library only: no extra dependency.

Two output modes:
- default (legacy): `json_schema` (default OUTPUT_SCHEMA) is sent as response_format json_object.
- constrained=True: response_format json_schema with the answer schema from output_schema.py.
  If the server rejects it (HTTP 400/422) the request is sent once more without it, and the
  returned Completion says constrained=False. Downstream parsing is unchanged either way.
"""

import http.client
import json
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from t2sql.generation.output_schema import answer_response_format
from t2sql.generation.prompt import OUTPUT_SCHEMA

CONNECT_TIMEOUT_S = 3.0  # fixed: a server that does not accept the TCP connection in 3 s is down
DEFAULT_MAX_TOKENS = 512  # reply budget; the prompt budget guard counts it too
REJECTED_RESPONSE_FORMAT = (400, 422)  # server does not support the requested response_format


class ModelServerError(Exception):
    """The server was unreachable, too slow, or returned an error."""


class ModelTruncatedError(ModelServerError):
    """The reply hit max_tokens (finish_reason 'length'), so the JSON is cut off."""


@dataclass(frozen=True)
class Completion:
    text: str
    seconds: float
    prompt_tokens: int | None
    completion_tokens: int | None
    constrained: bool = False  # True only if the server accepted the json_schema response_format
    finish_reason: str | None = None


def _post(
    base_url: str, body: dict[str, Any], timeout_s: float, connect_timeout_s: float
) -> tuple[int, dict[str, Any] | None]:
    """POST the body. Returns (status, parsed JSON) and parsed is None unless status is 200."""
    url = urlsplit(f"{base_url.rstrip('/')}/chat/completions")
    if url.scheme not in ("http", "https") or url.hostname is None:
        raise ModelServerError("LLM_BASE_URL must be an http(s) URL")
    connection_class = (
        http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    )
    path = url.path + (f"?{url.query}" if url.query else "")
    connection = connection_class(url.hostname, url.port, timeout=connect_timeout_s)
    try:
        connection.connect()  # the connect timeout applies here only
        assert connection.sock is not None  # set by connect()
        connection.sock.settimeout(timeout_s)  # the read timeout applies to every later recv()
        connection.request(
            "POST",
            path,
            body=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        response = connection.getresponse()
        status = response.status
        raw = response.read()
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # OSError covers refused connections and timeouts (TimeoutError / socket.timeout).
        raise ModelServerError(f"model server request failed: {exc}") from exc
    finally:
        connection.close()
    if status != 200:
        return status, None
    try:
        return status, json.loads(raw)
    except ValueError as exc:
        raise ModelServerError(f"model server request failed: {exc}") from exc


def chat(
    base_url: str,
    messages: list[dict[str, str]],
    *,
    model: str = "local",
    max_tokens: int = DEFAULT_MAX_TOKENS,
    temperature: float = 0.0,
    json_schema: dict[str, Any] | None = OUTPUT_SCHEMA,
    constrained: bool = False,
    timeout_s: float = 60.0,
    connect_timeout_s: float = CONNECT_TIMEOUT_S,
) -> Completion:
    """One chat completion. `timeout_s` is the read timeout (max silence between bytes).

    constrained=True asks the server for schema-constrained JSON (see output_schema.py); the
    Completion's `constrained` field says whether the server actually applied it.
    """
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    legacy_format = (
        {"type": "json_object", "schema": json_schema} if json_schema is not None else None
    )
    if constrained:
        body["response_format"] = answer_response_format()
    elif legacy_format is not None:
        body["response_format"] = legacy_format
    started = time.perf_counter()
    status, payload = _post(base_url, body, timeout_s, connect_timeout_s)
    applied = constrained
    if constrained and status in REJECTED_RESPONSE_FORMAT:
        # One plain retry: the same request the caller would get with constrained=False.
        if legacy_format is not None:
            body["response_format"] = legacy_format
        else:
            body.pop("response_format", None)
        status, payload = _post(base_url, body, timeout_s, connect_timeout_s)
        applied = False
    if status != 200 or payload is None:
        raise ModelServerError(f"model server returned HTTP {status}")
    seconds = time.perf_counter() - started
    try:
        choice = payload["choices"][0]
        text = choice["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ModelServerError(f"unexpected response shape: {str(payload)[:200]}") from exc
    finish_reason = choice.get("finish_reason")
    if constrained and finish_reason == "length":
        raise ModelTruncatedError(
            "model reply was cut off at max_tokens (finish_reason 'length'); raise --max-tokens"
        )
    usage = payload.get("usage") or {}
    return Completion(
        text,
        seconds,
        usage.get("prompt_tokens"),
        usage.get("completion_tokens"),
        constrained=applied,
        finish_reason=finish_reason,
    )


_BACKSLASH = chr(92)
_ESCAPE_LETTERS = frozenset("nrt")  # the two-character sequences a model sometimes emits


def normalise_sql_escapes(sql: str) -> str:
    """Turn a literal backslash + n, r or t (two characters) outside quotes into one space.

    Some replies carry SQL line breaks as the two characters backslash-n instead of a real newline,
    which sqlglot cannot parse. Anything inside single or double quotes is left alone, and SQL
    without such sequences is returned unchanged.
    """
    if _BACKSLASH not in sql:
        return sql
    out: list[str] = []
    quote: str | None = None  # the quote character we are inside, if any
    i = 0
    while i < len(sql):
        ch = sql[i]
        if (
            quote is None
            and ch == _BACKSLASH
            and i + 1 < len(sql)
            and sql[i + 1] in _ESCAPE_LETTERS
        ):
            out.append(" ")
            i += 2
            continue
        if ch in ("'", '"'):
            if quote is None:
                quote = ch
            elif quote == ch:
                quote = None  # a doubled quote closes and reopens, so the state stays right
        out.append(ch)
        i += 1
    return "".join(out)


def is_refusal(data: dict[str, Any]) -> bool:
    """True when a parsed reply is a refusal under the v4 contract: no SQL (null or blank) and a
    non-empty `reason`. Blank SQL without a reason is not a refusal (it stays an error)."""
    sql = data.get("sql")
    reason = data.get("reason")
    no_sql = sql is None or (isinstance(sql, str) and not sql.strip())
    return no_sql and isinstance(reason, str) and bool(reason.strip())


_SQL_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)


def sql_has_no_statement(sql: object) -> bool:
    """True when `sql` holds no statement: missing or null, blank, only semicolons, or only
    comments (for example "-- none"). A model writing this has not written a query."""
    if sql is None:
        return True
    if not isinstance(sql, str):
        return False
    return not _SQL_COMMENT.sub(" ", sql).strip(" \t\r\n;")


def no_sql_reply_reason(text: str) -> str | None:
    """Under the refusal contract: None unless the reply is a JSON object with no SQL.

    Returns the model's reason, else its first non-empty assumption, else "" (the caller then
    uses a generic sentence). An empty `sql` with no text at all is still a refusal, so a reply
    like this never goes down the repair loop."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not sql_has_no_statement(data.get("sql")):
        return None
    reason = data.get("reason")
    if isinstance(reason, str) and reason.strip():
        return reason.strip()
    assumptions = data.get("assumptions")
    if isinstance(assumptions, list):
        for item in assumptions:
            if str(item).strip():
                return str(item).strip()
    return ""


def parse_model_json(text: str, *, allow_refusal: bool = False) -> dict[str, Any] | None:
    """Parse the model's reply; return None when it is not a JSON object with a string `sql`.

    The one shared extraction point (production, eval and repair all go through it), so the
    literal-escape fix in `normalise_sql_escapes` applies to every path alike.
    With `allow_refusal=True` (v4 contract only) a refusal reply is returned with sql "" and its
    reason; every other reply is parsed exactly as before.
    """
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    if allow_refusal and is_refusal(data):
        data["sql"] = ""
        return data
    if not isinstance(data.get("sql"), str):
        return None
    data["sql"] = normalise_sql_escapes(data["sql"])
    return data
