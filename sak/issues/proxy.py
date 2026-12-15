"""The only way out of the agents' sandbox: a proxy to the Claude API.

It runs in its own container (sandbox.ensure), on the agents' internal network and on
an egress network nothing else joins. It forwards only the messages endpoints and adds
the real credentials, so the agent's container holds none (design/issue-agent.md,
Safety). Standard library only: the container mounts this file alone.
"""

import argparse
import http.client
import http.server
import json
import ssl
import sys
from pathlib import Path

ALLOWED = {("POST", "/v1/messages"), ("POST", "/v1/messages/count_tokens")}
DROP = {"host", "authorization", "x-api-key", "connection", "content-length"}
HOP = {"transfer-encoding", "connection", "content-length"}


def read_token(path: Path) -> str:
    """A `claude setup-token` token in a file, or the access token in Claude Code's
    ~/.claude/.credentials.json. Read on every request, so it can be replaced."""
    text = Path(path).read_text().strip()
    if text.startswith("{"):
        return json.loads(text)["claudeAiOauth"]["accessToken"]
    return text


def anthropic() -> http.client.HTTPConnection:  # pragma: no cover - real network
    return http.client.HTTPSConnection(
        "api.anthropic.com", context=ssl.create_default_context(), timeout=600
    )


def handler(*, token_file: Path, connect=anthropic):
    class Handler(http.server.BaseHTTPRequestHandler):
        def _forward(self):
            if (self.command, self.path.split("?")[0]) not in ALLOWED:
                self.send_error(403, "not allowed through the sandbox proxy")
                return
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            headers = {k: v for k, v in self.headers.items() if k.lower() not in DROP}
            headers["Authorization"] = f"Bearer {read_token(token_file)}"
            headers["Content-Length"] = str(len(body))
            try:
                upstream = connect()
                upstream.request(self.command, self.path, body=body, headers=headers)
                r = upstream.getresponse()
            except OSError as e:
                self.send_error(502, f"upstream: {e}")
                return
            self.send_response(r.status)
            for k, v in r.getheaders():
                if k.lower() not in HOP:
                    self.send_header(k, v)
            self.send_header("Connection", "close")
            self.end_headers()
            while chunk := r.read1(65536):
                self.wfile.write(chunk)
                self.wfile.flush()

        do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _forward

    return Handler


def main(argv: list[str]) -> None:  # pragma: no cover - container entry point
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--token-file", default="/run/claude-token")
    args = parser.parse_args(argv)
    h = handler(token_file=Path(args.token_file))
    http.server.ThreadingHTTPServer(("0.0.0.0", args.port), h).serve_forever()


if __name__ == "__main__":  # pragma: no cover - container entry point
    main(sys.argv[1:])
