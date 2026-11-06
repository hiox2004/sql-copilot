"""Talk to the model server over the OpenAI-compatible HTTP API (llama.cpp's llama-server today).

Only the base URL and a model name are needed, so the engine can be swapped (for example for vLLM)
without touching the rest of the code. Standard library only: no extra dependency.
"""

import http.client
import json
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from t2sql.generation.prompt import OUTPUT_SCHEMA

CONNECT_TIMEOUT_S = 3.0  # fixed: a server that does not accept the TCP connection in 3 s is down


class ModelServerError(Exception):
    """The server was unreachable, too slow, or returned an error."""


@dataclass(frozen=True)
class Completion:
    text: str
    seconds: float
    prompt_tokens: int | None
    completion_tokens: int | None


def chat(
    base_url: str,
    messages: list[dict[str, str]],
    *,
    model: str = "local",
    max_tokens: int = 512,
    temperature: float = 0.0,
    json_schema: dict[str, Any] | None = OUTPUT_SCHEMA,
    timeout_s: float = 60.0,
    connect_timeout_s: float = CONNECT_TIMEOUT_S,
) -> Completion:
    """One chat completion. `timeout_s` is the read timeout (max silence between bytes)."""
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if json_schema is not None:
        body["response_format"] = {"type": "json_object", "schema": json_schema}
    url = urlsplit(f"{base_url.rstrip('/')}/chat/completions")
    if url.scheme not in ("http", "https") or url.hostname is None:
        raise ModelServerError("LLM_BASE_URL must be an http(s) URL")
    connection_class = (
        http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    )
    path = url.path + (f"?{url.query}" if url.query else "")
    connection = connection_class(url.hostname, url.port, timeout=connect_timeout_s)
    started = time.perf_counter()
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
        if response.status != 200:
            raise ModelServerError(f"model server returned HTTP {response.status}")
        payload = json.loads(response.read())
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # OSError covers refused connections and timeouts (TimeoutError / socket.timeout).
        raise ModelServerError(f"model server request failed: {exc}") from exc
    finally:
        connection.close()
    seconds = time.perf_counter() - started
    try:
        text = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ModelServerError(f"unexpected response shape: {str(payload)[:200]}") from exc
    usage = payload.get("usage") or {}
    return Completion(text, seconds, usage.get("prompt_tokens"), usage.get("completion_tokens"))


def parse_model_json(text: str) -> dict[str, Any] | None:
    """Parse the model's reply; return None when it is not a JSON object with a string `sql`."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("sql"), str):
        return None
    return data
