"""Fetch a Goodreads shelf from the public custom widget.

The signed-out shelf page redirects to sign-in, RSS returns 404, and the old
XML list API is 401 without a developer key Goodreads no longer issues. The
custom widget still responds, but each response holds at most 100 books.
Stable sorts (date added, title, author, and so on) repeat the same window
when only the widget id changes. ``sort=random`` with a fresh widget id
returns a different sample. This module merges those windows and stops when
the unique count reaches the shelf size on the public profile, or when random
samples stop adding books.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field

from goodreads_taste_ranker.records import Book, BookIndex
from goodreads_taste_ranker.textutil import (
    authors_compatible,
    html_to_text,
    main_title,
    norm_text,
)

WIDGET_PARSER_VERSION = 1
WIDGET_PAGE_SIZE = 100

# Each pair is one stable window. Random sampling runs after these.
DEFAULT_SORTS: list[tuple[str, str]] = [
    ("date_added", "d"),
    ("date_added", "a"),
    ("title", "a"),
    ("title", "d"),
    ("author", "a"),
    ("author", "d"),
    ("avg_rating", "d"),
    ("avg_rating", "a"),
    ("num_ratings", "d"),
    ("num_ratings", "a"),
    ("rating", "d"),
    ("rating", "a"),
    ("date_pub", "d"),
    ("date_pub", "a"),
    ("year_pub", "d"),
    ("year_pub", "a"),
    ("date_read", "d"),
    ("date_read", "a"),
    ("date_started", "d"),
    ("date_started", "a"),
]

_SHELF_COUNT_RE = re.compile(
    r'href="/review/list/\d+[^"]*[?&]shelf=([^"&]+)"[^>]*>\s*'
    r"([^<(]*?)\s*(?:&lrm;|&#8206;)?\s*\(([\d,]+)\)",
    re.I,
)
_BOOK_ID_RE = re.compile(r"/books/\d+[a-z]/(\d+)(?:\.|_)")
_REVIEW_ID_RE = re.compile(r"review/show/(\d+)")
_AUTHOR_ID_RE = re.compile(r"author/show/(\d+)")
_STAR_FILE_RE = re.compile(r"([A-Za-z0-9_]*star[A-Za-z0-9_]*)\.png")


@dataclass
class HarvestResult:
    books: list[Book]
    expected_count: int | None
    requests: int
    incomplete: bool
    warnings: list[str] = field(default_factory=list)

    @property
    def fetched_count(self) -> int:
        return len(self.books)


def widget_url(user_id: str, shelf: str, sort: str, order: str, widget_id: str) -> str:
    from urllib.parse import urlencode

    query = urlencode(
        {
            "cover_position": "left",
            "num_books": str(WIDGET_PAGE_SIZE),
            "order": order,
            "shelf": shelf,
            "show_author": "1",
            "show_cover": "1",
            "show_rating": "1",
            "show_review": "0",
            "show_tags": "0",
            "show_title": "1",
            "sort": sort,
            "widget_id": widget_id,
        }
    )
    return f"https://www.goodreads.com/review/custom_widget/{user_id}?{query}"


def profile_url(user_id: str) -> str:
    return f"https://www.goodreads.com/user/show/{user_id}"


def fresh_widget_id() -> str:
    return str(1_000_000_000 + secrets.randbelow(1_000_000_000))


def parse_shelf_counts(html: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for shelf, _label, raw_count in _SHELF_COUNT_RE.findall(html or ""):
        counts[shelf] = int(raw_count.replace(",", ""))
    return counts


def extract_widget_html(raw: str) -> str:
    """Turn a widget JavaScript response into HTML. Pass through raw HTML."""
    if "widget_code" not in raw:
        return raw
    start = raw.find("widget_code")
    quote = raw.find("'", start)
    if quote < 0:
        return raw
    i = quote + 1
    out: list[str] = []
    while i < len(raw):
        ch = raw[i]
        if ch == "\\" and i + 1 < len(raw):
            nxt = raw[i + 1]
            if nxt == "n":
                out.append("\n")
            elif nxt == "r":
                out.append("\r")
            elif nxt == "t":
                out.append("\t")
            elif nxt == "u" and i + 5 < len(raw) and re.fullmatch(r"[0-9a-fA-F]{4}", raw[i + 2 : i + 6]):
                out.append(chr(int(raw[i + 2 : i + 6], 16)))
                i += 6
                continue
            else:
                out.append(nxt)
            i += 2
            continue
        if ch == "'":
            break
        out.append(ch)
        i += 1
    return "".join(out)


def parse_widget(raw: str) -> tuple[str | None, list[Book]]:
    html_text = extract_widget_html(raw)
    shelf_match = re.search(r"[?&]shelf=([A-Za-z0-9_-]+)", html_text)
    shelf = shelf_match.group(1) if shelf_match else None
    books: list[Book] = []
    parts = html_text.split("gr_custom_each_container")
    for part in parts[1:]:
        book = _parse_block(part)
        if book is not None:
            books.append(book)
    return shelf, books


def _parse_block(block: str) -> Book | None:
    title_match = re.search(r'<a title="(.*?)" rel=', block, re.S)
    if title_match:
        title = _clean_title(title_match.group(1))
    else:
        text_match = re.search(r'gr_custom_title_[^>]*>(.*?)</div>', block, re.S)
        if not text_match:
            return None
        title = html_to_text(text_match.group(1))
    if not title:
        return None
    author_match = re.search(r"by <a[^>]*>(.*?)</a>", block, re.S)
    author = html_to_text(author_match.group(1)) if author_match else None
    review_match = _REVIEW_ID_RE.search(block)
    author_id_match = _AUTHOR_ID_RE.search(block)
    book_id_match = _BOOK_ID_RE.search(block)
    return Book(
        title=title,
        author=author or None,
        book_id=book_id_match.group(1) if book_id_match else None,
        review_id=review_match.group(1) if review_match else None,
        author_id=author_id_match.group(1) if author_id_match else None,
        rating=_parse_rating(block),
    )


def _clean_title(value: str) -> str:
    text = value.replace("\\'", "'").replace('\\"', '"')
    return html_to_text(text)


def _parse_rating(block: str) -> float | None:
    region_match = re.search(r"gr_custom_rating_\d*[^>]*>(.*?)</div>", block, re.S)
    region = region_match.group(1) if region_match else block
    active = 0
    half = 0
    saw_star = False
    for name in _STAR_FILE_RE.findall(region):
        saw_star = True
        lowered = name.lower()
        if "inactive" in lowered:
            continue
        if "50pct" in lowered or "half" in lowered:
            half += 1
        elif "active" in lowered:
            active += 1
    if not saw_star or (active == 0 and half == 0):
        return None
    return float(active) + 0.5 * half


def widget_blocked(raw: str) -> bool:
    if "gr_custom_each_container" in raw or "widget_code" in raw:
        return False
    lowered = raw.lower()
    return "user/sign_in" in lowered or "please sign in" in lowered


def pick_book_id(title: str, author: str | None, hits: list[dict]) -> str | None:
    """Accept an autocomplete hit only when the main title matches.

    A near miss (a dramatized adaptation, a different series entry) is worse
    than a null book id, because downstream joins on that id.
    """
    wanted = main_title(title)
    if not wanted:
        return None
    chosen: str | None = None
    for hit in hits:
        found_title = hit.get("title") or hit.get("bookTitleBare") or ""
        if main_title(str(found_title)) != wanted:
            continue
        found_author = _hit_author(hit)
        if not authors_compatible(author, found_author):
            continue
        book_id = str(hit.get("bookId") or "")
        if not book_id.isdigit():
            continue
        if norm_text(str(found_title)) == norm_text(title):
            return book_id
        if chosen is None:
            chosen = book_id
    return chosen


def _hit_author(hit: dict) -> str:
    author = hit.get("author")
    if isinstance(author, dict):
        return str(author.get("name") or "")
    if isinstance(author, str):
        return author
    return ""


def fill_missing_book_ids(books: list[Book], lookup) -> int:
    """Fill coverless books from an autocomplete lookup.

    ``lookup(title)`` returns a list of hit dicts. Failures are skipped.
    A book id already used on the shelf is not assigned a second time.
    """
    taken = {book.book_id for book in books if book.book_id}
    filled = 0
    for book in books:
        if book.book_id or not book.title:
            continue
        try:
            hits = lookup(book.title)
        except Exception:
            continue
        if not isinstance(hits, list):
            continue
        book_id = pick_book_id(book.title, book.author, hits)
        if not book_id or book_id in taken:
            continue
        book.book_id = book_id
        taken.add(book_id)
        filled += 1
    return filled


def harvest_shelf(
    fetch_page,
    *,
    shelf: str,
    expected_count: int | None,
    max_requests: int,
    stall_limit: int,
    sorts: list[tuple[str, str]] | None = None,
    confirm_rounds: int = 2,
    log=None,
) -> HarvestResult:
    """Merge widget pages until the shelf looks complete.

    ``fetch_page(sort, order, request_index)`` returns ``(shelf_name, books)``
    or raises. A shelf name that does not match ``shelf`` is discarded.
    """
    index = BookIndex()
    warnings: list[str] = []
    requests = 0
    errors = 0
    planned = list(sorts if sorts is not None else DEFAULT_SORTS)

    def absorb(sort: str, order: str) -> int:
        nonlocal requests, errors
        if requests >= max_requests:
            return 0
        before = len(index.books)
        try:
            found_shelf, page = fetch_page(sort, order, requests)
        except Exception as exc:
            errors += 1
            warnings.append(f"{sort}/{order} failed: {exc}")
            requests += 1
            return 0
        requests += 1
        if found_shelf and found_shelf != shelf:
            warnings.append(f"{sort}/{order} returned shelf {found_shelf!r}, ignored")
            return 0
        for book in page:
            index.add(book)
        return len(index.books) - before

    def one(sort: str, order: str) -> int:
        added = absorb(sort, order)
        if log:
            expected = "" if expected_count is None else f"/{expected_count}"
            log(f"{shelf} {sort}/{order}: +{added} new, total {len(index.books)}{expected}")
        return added

    for sort, order in planned:
        if expected_count is not None and len(index.books) >= expected_count:
            break
        if requests >= max_requests:
            break
        one(sort, order)

    stall = 0
    while requests < max_requests:
        if expected_count is not None and len(index.books) >= expected_count:
            break
        if stall >= stall_limit:
            break
        order = "a" if requests % 2 == 0 else "d"
        added = one("random", order)
        stall = 0 if added else stall + 1

    # Two extra random samples after the profile count is met, in case that
    # count is slightly behind the shelf.
    if expected_count is not None and len(index.books) >= expected_count:
        for _ in range(max(0, confirm_rounds)):
            if requests >= max_requests:
                break
            order = "a" if requests % 2 == 0 else "d"
            one("random", order)

    incomplete = expected_count is not None and len(index.books) < expected_count
    if expected_count is None:
        warnings.append("Goodreads profile did not show a count for this shelf")
    if not index.books and errors:
        raise RuntimeError(warnings[-1] if warnings else "shelf fetch failed")
    return HarvestResult(
        books=index.books,
        expected_count=expected_count,
        requests=requests,
        incomplete=incomplete,
        warnings=warnings,
    )
