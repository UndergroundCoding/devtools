import json
import socket
import subprocess

import pytest

from sak import review

IP_OUT = """1: lo    inet 127.0.0.1/8 scope host lo
3: docker0    inet 172.17.0.1/16 brd 172.17.255.255 scope global docker0
4: br-5491310a8760    inet 172.18.0.1/16 scope global br-5491310a8760
5: tailscale0    inet 100.78.151.12/32 scope global tailscale0
6: wlp5s0    inet 192.168.0.19/24 brd 192.168.0.255 scope global dynamic wlp5s0
"""
TS_JSON = json.dumps(
    {
        "Self": {
            "DNSName": "box.tail1234.ts.net.",
            "TailscaleIPs": ["100.1.2.3", "fd7a::1"],
        }
    }
)


class Out:
    def __init__(self, table):
        self.table, self.calls = table, []

    def __call__(self, cmd):
        self.calls.append(cmd)
        for prefix, out in self.table.items():
            if cmd[: len(prefix.split())] == prefix.split():
                if isinstance(out, Exception):
                    raise out
                return out
        raise AssertionError(cmd)


def test_lan_ip_skips_virtual_interfaces():
    assert review.lan_ip(Out({"ip": IP_OUT})) == "192.168.0.19"


def test_lan_ip_none():
    assert (
        review.lan_ip(Out({"ip": "1: lo    inet 127.0.0.1/8 scope host lo\n"})) is None
    )


def test_tailnet():
    assert review.tailnet(Out({"tailscale status": TS_JSON})) == (
        "100.1.2.3",
        "box.tail1234.ts.net",
    )


@pytest.mark.parametrize(
    "err", [FileNotFoundError(), subprocess.CalledProcessError(1, "x"), ValueError()]
)
def test_tailnet_unavailable(err):
    assert review.tailnet(Out({"tailscale status": err})) == (None, None)


def test_listening():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    port = s.getsockname()[1]
    assert review.listening(port)
    s.close()
    assert not review.listening(port)


def test_https_port():
    assert review.https_port(8095) == 18095


def test_urls_http(monkeypatch, capsys):
    monkeypatch.setattr(review, "wait_for", lambda p: True)
    out = Out({"ip": IP_OUT, "tailscale status": TS_JSON})
    assert review.urls(8095, https=False, out=out) == 0
    text = capsys.readouterr().out
    assert "http://192.168.0.19:8095/" in text
    assert "http://100.1.2.3:8095/" in text
    assert "https://" not in text


def test_urls_https_starts_tailscale_serve(monkeypatch, capsys):
    monkeypatch.setattr(review, "wait_for", lambda p: True)
    out = Out({"ip": IP_OUT, "tailscale status": TS_JSON, "tailscale serve": ""})
    assert review.urls(8095, https=True, out=out) == 0
    assert [
        "tailscale",
        "serve",
        "--bg",
        "--https=18095",
        "http://localhost:8095",
    ] in out.calls
    assert "https://box.tail1234.ts.net:18095/" in capsys.readouterr().out


def test_urls_https_without_tailscale(monkeypatch, capsys):
    monkeypatch.setattr(review, "wait_for", lambda p: True)
    out = Out({"ip": IP_OUT, "tailscale status": FileNotFoundError()})
    assert review.urls(8095, https=True, out=out) == 1
    text = capsys.readouterr()
    assert "Tailscale" in text.err


def test_urls_warns_when_nothing_listens(monkeypatch, capsys):
    monkeypatch.setattr(review, "wait_for", lambda p: False)
    out = Out({"ip": "", "tailscale status": FileNotFoundError()})
    assert review.urls(8095, https=False, out=out) == 1
    assert "nothing is listening on 8095" in capsys.readouterr().err


def test_registry(tmp_path):
    for name, port in (("radio", "8095"), ("site", "8766"), ("clash", "8095")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "Makefile").write_text(f"X := 1\nREVIEW_PORT := {port}\n")
    (tmp_path / "noport").mkdir()
    (tmp_path / "noport" / "Makefile").write_text("all:\n")
    (tmp_path / "plain").mkdir()
    assert review.registry(tmp_path) == {8095: ["clash", "radio"], 8766: ["site"]}


def test_ports_lists_and_flags_clashes(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DEVTOOLS_PROJECTS", str(tmp_path))
    monkeypatch.setattr(
        review, "registry", lambda root: {8095: ["clash", "radio"], 8766: ["site"]}
    )
    monkeypatch.setattr(review, "listening", lambda p: p == 8766)
    assert review.ports() == 1
    text = capsys.readouterr().out
    assert "8095" in text and "CLASH" in text and "8766  site  (listening)" in text


def test_ports_ok(monkeypatch, capsys):
    monkeypatch.delenv("DEVTOOLS_PROJECTS", raising=False)
    seen = []
    monkeypatch.setattr(
        review, "registry", lambda root: seen.append(root) or {8766: ["site"]}
    )
    monkeypatch.setattr(review, "listening", lambda p: False)
    assert review.ports() == 0
    assert str(seen[0]) == str(review.Path.home())


def test_default_out():
    assert review._out(["echo", "hi"]) == "hi\n"


def test_main(monkeypatch):
    seen = []
    monkeypatch.setattr(
        review, "urls", lambda port, https: seen.append((port, https)) or 0
    )
    assert review.main(["8095"]) == 0
    assert review.main(["--https", "8095"]) == 0
    assert seen == [(8095, False), (8095, True)]


def test_wait_for_retries_until_responding(monkeypatch):
    answers = iter([False, False, True])
    monkeypatch.setattr(review, "responding", lambda p: next(answers))
    naps = []
    monkeypatch.setattr(review.time, "sleep", naps.append)
    assert review.wait_for(8095, timeout=5)
    assert len(naps) == 2


def test_wait_for_gives_up(monkeypatch):
    monkeypatch.setattr(review, "responding", lambda p: False)
    clock = iter(range(100))
    monkeypatch.setattr(review.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(review.time, "sleep", lambda s: None)
    assert not review.wait_for(8095, timeout=3)


def test_tailnet_without_ipv4():
    ts = json.dumps({"Self": {"DNSName": "box.ts.net.", "TailscaleIPs": ["fd7a::1"]}})
    assert review.tailnet(Out({"tailscale status": ts})) == (None, "box.ts.net")


def _serve(handler_cls):
    import http.server
    import threading

    srv = http.server.HTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_responding_true_for_any_http_status():
    import http.server

    class Redirect(http.server.BaseHTTPRequestHandler):
        def do_HEAD(self):
            self.send_response(302)
            self.send_header("Location", "/login")
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = _serve(Redirect)
    try:
        assert review.responding(srv.server_address[1])
    finally:
        srv.shutdown()


def test_responding_false_when_socket_accepts_then_drops():
    # what Docker's port proxy does while the app inside isn't up yet
    import threading

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()

    def drop():
        conn, _ = s.accept()
        conn.close()

    threading.Thread(target=drop, daemon=True).start()
    try:
        assert not review.responding(s.getsockname()[1])
    finally:
        s.close()


def test_responding_false_when_nothing_listens():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert not review.responding(port)
