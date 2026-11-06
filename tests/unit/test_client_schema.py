"""Constrained JSON mode of client.chat, against a mock OpenAI-compatible server on 127.0.0.1."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from t2sql.generation.client import ModelServerError, ModelTruncatedError, chat
from t2sql.generation.output_schema import ANSWER_NAME, ANSWER_SCHEMA

MESSAGES = [{"role": "user", "content": "how many customers"}]
GOOD_REPLY = '{"sql": "SELECT 1", "assumptions": []}'


class MockServer:
    """Replies to each POST with the next scripted (status, finish_reason, content) entry."""

    def __init__(self, script):
        self.script = list(script)
        self.bodies: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                outer.bodies.append(json.loads(self.rfile.read(length)))
                status, finish, content = outer.script.pop(0)
                if status != 200:
                    payload = b'{"error": "unsupported"}'
                else:
                    payload = json.dumps(
                        {
                            "choices": [{"message": {"content": content}, "finish_reason": finish}],
                            "usage": {"prompt_tokens": 7, "completion_tokens": 3},
                        }
                    ).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


def test_schema_sent_when_constrained_on():
    with MockServer([(200, "stop", GOOD_REPLY)]) as server:
        reply = chat(server.url, MESSAGES, constrained=True)
    fmt = server.bodies[0]["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"] == {"name": ANSWER_NAME, "schema": ANSWER_SCHEMA, "strict": True}
    assert reply.constrained is True
    assert reply.finish_reason == "stop"


def test_schema_absent_when_constrained_off():
    with MockServer([(200, "stop", GOOD_REPLY)]) as server:
        reply = chat(server.url, MESSAGES, json_schema=None)
    assert "response_format" not in server.bodies[0]
    assert reply.constrained is False


def test_default_off_keeps_legacy_json_object_format():
    with MockServer([(200, "stop", GOOD_REPLY)]) as server:
        reply = chat(server.url, MESSAGES)
    assert server.bodies[0]["response_format"]["type"] == "json_object"
    assert reply.constrained is False


def test_fallback_on_400_sends_plain_request_once_and_records_unconstrained():
    script = [(400, None, None), (200, "stop", GOOD_REPLY)]
    with MockServer(script) as server:
        reply = chat(server.url, MESSAGES, json_schema=None, constrained=True)
    assert len(server.bodies) == 2
    assert server.bodies[0]["response_format"]["type"] == "json_schema"
    assert "response_format" not in server.bodies[1]
    assert reply.constrained is False
    assert reply.text == GOOD_REPLY


def test_fallback_on_422_uses_legacy_format_when_default_schema_given():
    script = [(422, None, None), (200, "stop", GOOD_REPLY)]
    with MockServer(script) as server:
        reply = chat(server.url, MESSAGES, constrained=True)
    assert server.bodies[1]["response_format"]["type"] == "json_object"
    assert reply.constrained is False


def test_fallback_failure_raises():
    with MockServer([(400, None, None), (500, None, None)]) as server:
        with pytest.raises(ModelServerError, match="HTTP 500"):
            chat(server.url, MESSAGES, json_schema=None, constrained=True)


def test_length_truncation_raises_when_constrained():
    with MockServer([(200, "length", '{"sql": "SELECT')]) as server:
        with pytest.raises(ModelTruncatedError, match="max_tokens"):
            chat(server.url, MESSAGES, json_schema=None, constrained=True)


def test_length_is_not_checked_in_default_mode():
    with MockServer([(200, "length", '{"sql": "SELECT')]) as server:
        reply = chat(server.url, MESSAGES)
    assert reply.finish_reason == "length"


def test_truncation_error_is_a_model_server_error():
    assert issubclass(ModelTruncatedError, ModelServerError)
