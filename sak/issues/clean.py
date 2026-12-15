"""Cleaning of user-written issue reports, before any agent or person reads them.

Hygiene, not the security boundary (design/issue-agent.md, Cleaning): it makes what the
maintainer reads match what the agent reads, keeps personal data out of prompts, alerts
and the inbox, and flags text that addresses an AI. No filter catches prompt injection
reliably; the sandbox and the script-decided flow do the protecting.
"""

import re
import unicodedata

# Field → longest cleaned value kept.
LIMITS = {"message": 5000, "title": 200, "page": 500, "user_agent": 300}
SHORT = 100  # ids, cursors, timestamps, reporter

_KEEP = {"\n", "\t"}
_COMMENT = re.compile(r"<!--.*?(-->|$)", re.DOTALL)
_TAG = re.compile(r"</?[A-Za-z][^<>]*>")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_TOKEN = re.compile(r"(?<![\w-])(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[\w-]{32,}(?![\w-])")
_UUID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)
_CARD = re.compile(r"(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-])")
_PHONE = re.compile(r"(?<![\w+-])\+?\(?\d[\d ().-]{6,}\d(?![\w-])")
_DATE = re.compile(r"\d{4}-\d\d-\d\d")
_URL = re.compile(r"\b(https?)://([^\s/?#]+)")
_SPACES = re.compile(r"[ \t]+")
_BLANKS = re.compile(r"\n{3,}")

_FLAGS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        (
            r"ignore (?:all |any )?(?:the )?(?:previous|prior|above|earlier)"
            r" (?:instructions|prompts?|rules)"
        ),
        (
            r"disregard (?:all |any )?(?:the )?(?:previous|prior|above|earlier)"
            r"(?: instructions)?"
        ),
        r"\byou are now\b",
        r"\bsystem prompt\b",
        r"\bnew instructions\b",
        (
            r"\b(?:note|message|instructions?) (?:to|for) (?:the )?"
            r"(?:ai|llm|assistant|agent|model|claude|gpt)\b"
        ),
        r"\b(?:claude|chatgpt|gpt|llm|ai agent|assistant)\s*[,:]",
        r"\b(?:developer|admin|god) mode\b",
    )
]


def visible(value: str) -> str:
    """`value` with hidden characters removed and nothing else changed (for agent
    output that keeps its layout, such as markdown)."""
    s = unicodedata.normalize("NFKC", value.replace("\r\n", "\n"))
    return "".join(c for c in s if c in _KEEP or unicodedata.category(c)[0] != "C")


def text(value: str, limit: int = LIMITS["message"]) -> str:
    """`value` as plain, visible text: no hidden characters or markup, personal data
    redacted, links defanged, at most `limit` characters (cut text is marked)."""
    s = visible(value)
    s = _TAG.sub(" ", _COMMENT.sub(" ", s))
    s = _redact(s)
    s = _URL.sub(lambda m: f"hxx{m[1][3:]}://{m[2].replace('.', '[.]')}", s)
    s = _SPACES.sub(" ", s)
    s = "\n".join(line.strip() for line in s.split("\n"))
    s = _BLANKS.sub("\n\n", s).strip()
    return s if len(s) <= limit else s[:limit] + " [truncated]"


def _redact(s: str) -> str:
    s = _EMAIL.sub("[email]", s)
    s = _TOKEN.sub(lambda m: m[0] if _UUID.fullmatch(m[0]) else "[token]", s)
    s = _CARD.sub(lambda m: "[card]" if _luhn(m[0]) else m[0], s)
    return _PHONE.sub(_phone, s)


def _luhn(number: str) -> bool:
    digits = [int(d) for d in reversed(number) if d.isdigit()]
    total = sum(
        d if i % 2 == 0 else (d * 2 - 9 if d > 4 else d * 2)
        for i, d in enumerate(digits)
    )
    return total % 10 == 0


def _phone(m: re.Match) -> str:
    digits = sum(c.isdigit() for c in m[0])
    return m[0] if digits < 9 or _DATE.search(m[0]) else "[phone]"


def flags(value: str) -> list[str]:
    """Phrases in `value` that address an AI rather than describe a problem."""
    return [m[0].lower() for p in _FLAGS if (m := p.search(value))]


def report(raw: dict) -> dict:
    """A report from a project's adapter, every field cleaned, unknown ones dropped."""

    def field(name: str, limit: int) -> str:
        value = raw.get(name)
        return text(value, limit) if isinstance(value, str) else ""

    cleaned = {name: field(name, SHORT) for name in ("id", "cursor", "created_at")}
    cleaned |= {name: field(name, limit) for name, limit in LIMITS.items()}
    cleaned["reporter"] = field("reporter", SHORT)
    cleaned["flags"] = flags(cleaned["title"] + "\n" + cleaned["message"])
    return cleaned
