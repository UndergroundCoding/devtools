"""Alerts: ntfy pushes, or a configured command."""

import json

from sak.issues import alerts


class Post:
    def __init__(self, error=None):
        self.sent, self.error = [], error

    def __call__(self, request, timeout):
        if self.error:
            raise self.error
        self.sent.append((request.full_url, json.loads(request.data)))
        return self

    def close(self):
        pass


def ntfy(tmp_path, post):
    (tmp_path / "topic").write_text("fixes-x1\n")
    conf = {"server": "http://ntfy:80", "topic_file": str(tmp_path / "topic")}
    return alerts.sender({"ntfy": conf}, post)


def test_a_push_has_a_title_a_text_and_a_button(tmp_path):
    post = Post()
    ntfy(tmp_path, post)(alerts.Alert("Fix ready\nUndo works", link="http://h/r/1"))
    [(url, sent)] = post.sent
    assert url == "http://ntfy:80"
    assert (sent["topic"], sent["title"], sent["message"]) == (
        "fixes-x1",
        "Fix ready",
        "Undo works",
    )
    assert sent["click"] == sent["actions"][0]["url"] == "http://h/r/1"
    assert sent["priority"] == 4


def test_a_quiet_push_makes_no_noise_and_needs_no_link(tmp_path):
    post = Post()
    ntfy(tmp_path, post)(alerts.Alert("Live", quiet=True))
    [(_, sent)] = post.sent
    assert sent["priority"] == 2 and "actions" not in sent
    assert sent["message"] == "Live"


def test_a_long_push_is_cut_to_what_ntfy_shows_as_text(tmp_path):
    post = Post()
    ntfy(tmp_path, post)("T\n" + "é" * 4000)
    message = post.sent[0][1]["message"]
    assert len(message.encode()) < 4096 and message.endswith("[…]")


def test_a_push_that_fails_is_reported_not_raised(tmp_path, capsys):
    ntfy(tmp_path, Post(OSError("down")))("T")
    assert "notify failed: down" in capsys.readouterr().err


def test_a_command_gets_the_alert_and_its_link(tmp_path):
    out = tmp_path / "sent"
    alerts.sender({"notify": f"tee {out}"})(alerts.Alert("hello\nthere", link="L"))
    assert out.read_text() == "hello\nthere\n\nL"


def test_a_failing_command_is_reported_not_raised(capsys):
    alerts.command("false")("x")
    assert "notify failed" in capsys.readouterr().err


def test_without_a_channel_alerts_are_printed(capsys):
    alerts.sender({})("hello")
    assert "hello" in capsys.readouterr().out
