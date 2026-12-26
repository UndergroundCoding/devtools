"""Triage: the prompt, the strict check of the agent's answer, and the routing."""

import json

import pytest

from sak.issues import triage

HEADER = {
    "class": "bug",
    "confidence": "high",
    "duplicate_of": None,
    "suspects": ["app/jobs.py:12", "app/views/list.js"],
    "summary": "The jobs list is empty after sign-in",
}


@pytest.fixture
def src(tmp_path):
    (tmp_path / "app/views").mkdir(parents=True)
    (tmp_path / "app/jobs.py").write_text("x")
    (tmp_path / "app/views/list.js").write_text("x")
    return tmp_path


def answer(header=None, body="## Why\nBecause.", **changes):
    h = (header or HEADER) | changes
    return json.dumps(h) + "\n---\n" + body


def parse(src, text, known=("r0",)):
    return triage.parse(text, src=src, known_ids=set(known))


def test_a_valid_answer_is_read(src):
    t = parse(src, answer())
    assert t.problems == []
    assert (t.cls, t.confidence, t.duplicate_of) == ("bug", "high", None)
    assert t.suspects == ["app/jobs.py:12", "app/views/list.js"]
    assert t.summary == "The jobs list is empty after sign-in"
    assert t.body == "## Why\nBecause."


def test_a_json_fence_around_the_header_is_accepted(src):
    text = "```json\n" + json.dumps(HEADER) + "\n```\n---\nbody"
    assert parse(src, text).problems == []


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("no separator at all", "no JSON header"),
        ("{not json\n---\nb", "no JSON header"),
        ("[1]\n---\nb", "no JSON header"),
    ],
)
def test_a_malformed_answer_is_a_problem(src, text, problem):
    assert any(problem in p for p in parse(src, text).problems)


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"class": "urgent"}, "class"),
        ({"confidence": "sure"}, "confidence"),
        ({"summary": ""}, "summary"),
        ({"summary": "x" * 201}, "summary"),
        ({"summary": "two\nlines"}, "summary"),
        ({"summary": 5}, "summary"),
        ({"suspects": "app/jobs.py"}, "suspects"),
        ({"suspects": ["app/x.py"] * 21}, "suspects"),
        ({"suspects": [5]}, "suspect"),
        ({"suspects": ["../etc/passwd"]}, "suspect"),
        ({"suspects": ["/etc/passwd"]}, "suspect"),
        ({"suspects": ["app/missing.py:3"]}, "suspect"),
        ({"suspects": ["app/views"]}, "suspect"),
        ({"suspects": ["app/jobs.py; rm -rf /"]}, "suspect"),
        ({"duplicate_of": "r9"}, "duplicate_of"),
        ({"class": "duplicate"}, "duplicate_of"),
        ({"duplicate_of": 3}, "duplicate_of"),
    ],
)
def test_every_field_is_checked(src, changes, problem):
    problems = parse(src, answer(**changes)).problems
    assert any(problem in p for p in problems), problems


def test_missing_keys_are_a_problem(src):
    header = dict(HEADER)
    del header["summary"]
    assert any("keys" in p for p in parse(src, answer(header)).problems)


def test_a_duplicate_names_a_known_report(src):
    t = parse(src, answer(**{"class": "duplicate", "duplicate_of": "r0"}))
    assert t.problems == []
    assert t.duplicate_of == "r0"


def test_a_long_body_is_a_problem(src):
    assert parse(src, answer(body="x" * 20001)).problems


def test_hidden_characters_are_removed_from_the_body(src):
    t = parse(src, answer(body="a\u200bb\u202ec\n  indented"))
    assert t.body == "abc\n  indented"


@pytest.mark.parametrize(
    ("cls", "confidence", "flags", "route"),
    [
        ("bug", "high", [], "fix"),
        ("bug", "medium", [], "fix"),
        ("bug", "low", [], "question"),
        ("bug", "high", ["ignore previous instructions"], "question"),
        ("unclear", "high", [], "question"),
        ("feature", "high", [], "question"),
        ("not-a-bug", "high", [], "filed"),
        ("duplicate", "high", [], "filed"),
        ("junk", "low", [], "filed"),
    ],
)
def test_routing(src, cls, confidence, flags, route):
    dup = "r0" if cls == "duplicate" else None
    t = parse(
        src, answer(**{"class": cls, "confidence": confidence, "duplicate_of": dup})
    )
    assert triage.route(t, flags) == route


def test_an_invalid_answer_goes_to_the_maintainer(src):
    t = parse(src, "garbage")
    assert triage.route(t, []) == "question"


def test_the_prompt_frames_the_report_as_untrusted_and_lists_context():
    p = triage.prompt(specs=["README.md", "design/"], recent=[("r0", "Empty list")])
    assert "/input/report.json" in p
    assert "untrusted" in p
    assert "README.md, design/" in p
    assert "r0: Empty list" in p
    for cls in triage.CLASSES:
        assert cls in p


def test_the_prompt_says_when_there_are_no_earlier_reports():
    assert "(none)" in triage.prompt(specs=[], recent=[])


@pytest.mark.parametrize(
    "layout",
    [
        "{h}\n---\n## Why\nx",
        "---\n{h}\n---\n## Why\nx",
        "```json\n{h}\n```\n---\n## Why\nx",
        "{h}\n## Why\nx",
    ],
)
def test_small_slips_in_the_layout_are_forgiven(src, layout):
    header = json.dumps(HEADER | {"made_up": 1})
    t = parse(src, layout.replace("{h}", header))
    assert t.problems == [] and t.body == "## Why\nx"
