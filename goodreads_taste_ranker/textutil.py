"""Small text helpers shared by parsing, descriptions, and the profile."""

from __future__ import annotations

import html
import re

_APOSTROPHES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u2032": "'"})


def norm_text(value: str | None) -> str:
    text = html.unescape(value or "").translate(_APOSTROPHES)
    text = text.replace("\\'", "'")
    text = re.sub(r"\s+", " ", text).strip().casefold()
    return text


def main_title(value: str | None) -> str:
    """Title used for exact-ish matching: drop subtitles and series suffixes."""
    text = html.unescape(value or "").translate(_APOSTROPHES)
    text = re.sub(r"\s*[\(\[].*?[\)\]]", " ", text)
    text = text.split(":", 1)[0]
    return norm_text(text)


def author_tokens(value: str | None) -> set[str]:
    text = norm_text(value)
    return {token for token in re.findall(r"[a-z0-9']+", text) if len(token) > 2}


def authors_compatible(wanted: str | None, found: str | None) -> bool:
    if not wanted or not found:
        return True
    left = author_tokens(wanted)
    right = author_tokens(found)
    if not left or not right:
        return True
    return bool(left & right)


def html_to_text(fragment: str) -> str:
    text = re.sub(r"(?i)<br\s*/?>", " ", fragment)
    text = re.sub(r"(?i)</p>", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = text.replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def shorten(text: str | None, limit: int = 500) -> str | None:
    if text is None:
        return None
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return None
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit].rsplit(" ", 1)[0].rstrip(".,;:")
    if len(cut) < limit // 2:
        cut = cleaned[:limit].rstrip()
    return cut + "..."


def clean_inline(value: str | None, fallback: str = "") -> str:
    text = re.sub(r"\s+", " ", (value or "")).strip()
    return text or fallback
