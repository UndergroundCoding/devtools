"""The proxy between the sandbox and the Claude API: it adds the credentials, so the
agent's container never holds them, and forwards only the messages endpoints."""

import http.client
import http.server
import json
import threading
from typing import ClassVar

import pytest

from sak.issues import proxy


class Upstream(http.server.BaseHTTPRequestHandler):
    """Stands in for api.anthropic.com and records what it received."""

    seen: ClassVar[list] = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        Upstream.seen.append((self.path, dict(self.headers), body))
        payload = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


def serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def upstream():
    Upstream.seen = []
    server = serve(http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream))
    yield server
    server.shutdown()


@pytest.fixture
def token_file(tmp_path):
    path = tmp_path / "token"
    path.write_text("real-token\n")
    return path


@pytest.fixture
def through(upstream, token_file):
    port = upstream.server_address[1]
    handler = proxy.handler(
        token_file=token_file,
        connect=lambda: http.client.HTTPConnection("127.0.0.1", port),
    )
    server = serve(http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler))

    def request(method, path, body=b"{}", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1])
        conn.request(method, path, body=body, headers=headers or {})
        r = conn.getresponse()
        return r.status, r.read()

    yield request
    server.shutdown()


def test_messages_are_forwarded_with_the_real_token(through):
    status, body = through(
        "POST",
        "/v1/messages?beta=true",
        body=b'{"model": "x"}',
        headers={"Authorization": "Bearer sandbox", "x-api-key": "k", "X-Other": "1"},
    )
    assert (status, json.loads(body)) == (200, {"ok": True})
    [(path, headers, body)] = Upstream.seen
    assert path == "/v1/messages?beta=true"
    assert headers["Authorization"] == "Bearer real-token"
    assert "x-api-key" not in {k.lower() for k in headers}
    assert headers["X-Other"] == "1"
    assert body == b'{"model": "x"}'


def test_count_tokens_is_forwarded(through):
    assert through("POST", "/v1/messages/count_tokens")[0] == 200


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/v1/messages"),
        ("POST", "/v1/files"),
        ("POST", "/api/oauth/profile"),
        ("POST", "/v1/messages/../files"),
    ],
)
def test_anything_else_is_refused(through, method, path):
    assert through(method, path)[0] == 403
    assert Upstream.seen == []


def test_the_token_is_read_from_claude_credentials_json(tmp_path):
    path = tmp_path / "credentials.json"
    path.write_text(json.dumps({"claudeAiOauth": {"accessToken": "from-json"}}))
    assert proxy.read_token(path) == "from-json"


def test_a_plain_token_file_is_read(token_file):
    assert proxy.read_token(token_file) == "real-token"


def test_an_upstream_failure_is_a_502(token_file):
    def broken():
        raise OSError("down")

    handler = proxy.handler(token_file=token_file, connect=broken)
    server = serve(http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler))
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1])
    conn.request("POST", "/v1/messages", body=b"{}")
    assert conn.getresponse().status == 502
    server.shutdown()
