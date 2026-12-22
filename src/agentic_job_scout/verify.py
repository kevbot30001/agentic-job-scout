"""Checks that keep model output honest.

- A quote must appear in its source text (case-, whitespace-, quote- and
  dash-insensitive; ``…`` may join two verbatim pieces).
- Deadlines and salaries are parsed by code from a verified quote, never taken
  from the model's paraphrase.
- Drafts (cover letters, answers) are checked sentence by sentence: names,
  numbers and technical terms must appear in the résumé or the posting.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from .sources.base import Salary

QUOTE_CHARS = str.maketrans(
    {"“": '"', "”": '"', "‘": "'", "’": "'", "–": "-", "—": "-", "\u00a0": " ", "•": " "}
)
MIN_PIECE = 12


def normalize_text(text: str) -> str:
    text = text.translate(QUOTE_CHARS).lower()
    text = re.sub(r"^\s*[-*]\s+", " ", text, flags=re.M)
    return " ".join(text.split())


def quote_in(quote: str, source_normalized: str) -> bool:
    pieces = [normalize_text(p) for p in re.split(r"\.\.\.|…", quote)]
    pieces = [p.strip(" .,;:") for p in pieces if p.strip(" .,;:")]
    if not pieces or sum(len(p) for p in pieces) < MIN_PIECE:
        return False
    return all(piece in source_normalized for piece in pieces)


MONTHS = {
    m: i + 1
    for i, names in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ]
    )
    for m in names
}
MONTH_RE = "|".join(sorted(MONTHS, key=len, reverse=True))
DATE_PATTERNS = (
    re.compile(rf"\b({MONTH_RE})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(20\d\d)\b", re.I),
    re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({MONTH_RE})\.?,?\s+(20\d\d)\b", re.I),
    re.compile(r"\b(20\d\d)-(\d{2})-(\d{2})\b"),
)


def parse_date(text: str) -> datetime | None:
    for index, pattern in enumerate(DATE_PATTERNS):
        match = pattern.search(text)
        if not match:
            continue
        try:
            if index == 0:
                month, day, year = MONTHS[match.group(1).lower()], match.group(2), match.group(3)
            elif index == 1:
                day, month, year = match.group(1), MONTHS[match.group(2).lower()], match.group(3)
            else:
                year, month, day = match.group(1), match.group(2), match.group(3)
            return datetime(int(year), int(month), int(day), 23, 59, tzinfo=UTC)
        except (ValueError, KeyError):
            continue
    return None


CURRENCY_SYMBOLS = {
    "s$": "SGD",
    "sgd": "SGD",
    "us$": "USD",
    "usd": "USD",
    "$": "USD",
    "£": "GBP",
    "gbp": "GBP",
    "€": "EUR",
    "eur": "EUR",
    "ca$": "CAD",
    "cad": "CAD",
    "a$": "AUD",
    "aud": "AUD",
    "₹": "INR",
    "inr": "INR",
    "¥": "JPY",
    "jpy": "JPY",
}
AMOUNT = r"(\d{1,3}(?:[,\s]\d{3})+|\d+(?:\.\d+)?)\s*([kKmM])?"
SALARY_RE = re.compile(
    r"(s\$|us\$|ca\$|a\$|sgd|usd|gbp|eur|cad|aud|inr|jpy|\$|£|€|₹|¥)\s*"
    + AMOUNT
    + r"(?:\s*(?:-|–|to)\s*(?:s\$|us\$|ca\$|a\$|sgd|usd|gbp|eur|cad|aud|\$|£|€)?\s*"
    + AMOUNT
    + r")?",
    re.I,
)


def _amount(number: str, suffix: str | None) -> float:
    value = float(re.sub(r"[,\s]", "", number))
    if suffix and suffix.lower() == "k":
        value *= 1000
    elif suffix and suffix.lower() == "m":
        value *= 1_000_000
    return value


def parse_salary(text: str) -> Salary | None:
    match = SALARY_RE.search(text)
    if not match:
        return None
    currency = CURRENCY_SYMBOLS.get(match.group(1).lower())
    low = _amount(match.group(2), match.group(3))
    high = _amount(match.group(4), match.group(5)) if match.group(4) else None
    lowered = text.lower()
    if re.search(r"per\s+month|/\s*month|monthly|/mth|a month", lowered):
        period = "month"
    elif re.search(r"per\s+hour|/\s*h(ou)?r|hourly", lowered):
        period = "hour"
    elif re.search(r"per\s+(year|annum)|/\s*y(ea)?r|annual|yearly|p\.a\.", lowered) or low >= 20000:
        period = "year"
    else:
        period = None
    if low < 100 and period != "hour":
        return None
    return Salary(
        minimum=low,
        maximum=high,
        currency=currency,
        period=period,
        text=" ".join(match.group(0).split()),
        source="quoted",
    )


# --- Draft grounding --------------------------------------------------------------------

TERM_RE = re.compile(
    r"\b(?:[A-Z][a-zA-Z0-9+#.]*(?:\s+[A-Z][a-zA-Z0-9+#.]*)*|\d[\d,.]*%?|[a-z]+[A-Z+#][\w+#]*)\b"
)
COMMON_CAPITALIZED = {
    "i",
    "my",
    "the",
    "this",
    "that",
    "these",
    "in",
    "at",
    "as",
    "with",
    "and",
    "for",
    "dear",
    "hiring",
    "manager",
    "team",
    "sincerely",
    "regards",
    "best",
    "thank",
    "you",
    "your",
    "we",
    "our",
    "it",
    "if",
    "when",
    "while",
    "during",
    "since",
    "after",
    "before",
    "over",
    "both",
    "each",
    "one",
    "two",
    "three",
    "most",
    "many",
    "a",
    "an",
    "to",
    "of",
    "on",
    "by",
}


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", text)
    return [part.strip() for part in parts if len(part.strip()) > 3]


def unsupported_terms(sentence: str, sources_normalized: str) -> list[str]:
    missing = []
    for match in TERM_RE.finditer(sentence):
        term = match.group(0).strip(".,")
        words = term.split()
        if not term or (len(words) == 1 and term.lower() in COMMON_CAPITALIZED):
            continue
        if term[:1].isupper() and len(words) == 1 and match.start() == 0:
            continue  # sentence-initial capital
        if normalize_text(term) not in sources_normalized:
            missing.append(term)
    return list(dict.fromkeys(missing))
