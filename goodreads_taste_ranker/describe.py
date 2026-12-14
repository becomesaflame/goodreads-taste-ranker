"""Short descriptions for to-read books.

The Goodreads book page is the best match because it is the same book id.
Open Library and Google Books are fallbacks. A missing description does not
fail the run; the question then says the description is unavailable.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import quote, urlencode

from goodreads_taste_ranker.http import HttpError
from goodreads_taste_ranker.records import Book
from goodreads_taste_ranker.textutil import (
    authors_compatible,
    html_to_text,
    main_title,
    shorten,
)

DESCRIPTION_LIMIT = 500
_FORMATTED_RE = re.compile(r'<span class="Formatted">(.*?)</span>', re.S)


def extract_goodreads_description(html: str) -> str | None:
    """Pull the book blurb, not a later review that uses the same span class."""
    if not html:
        return None
    start = html.find('id="description"')
    if start < 0:
        return None
    end = min(len(html), start + 20000)
    for marker in (
        "BookPageMetadataSection__genres",
        "FeaturedPerson__info",
        "ReviewsSection",
    ):
        pos = html.find(marker, start + 1)
        if start < pos < end:
            end = pos
    spans = _FORMATTED_RE.findall(html[start:end])
    texts = [html_to_text(span) for span in spans]
    texts = [text for text in texts if text]
    if not texts:
        return None
    return shorten(max(texts, key=len), DESCRIPTION_LIMIT)


def extract_openlibrary_description(payload: dict) -> str | None:
    if not isinstance(payload, dict):
        return None
    desc = payload.get("description")
    if isinstance(desc, dict):
        desc = desc.get("value")
    if not isinstance(desc, str):
        return None
    return shorten(html_to_text(desc), DESCRIPTION_LIMIT)


def extract_google_books_description(payload: dict, title: str, author: str | None) -> str | None:
    if not isinstance(payload, dict):
        return None
    items = payload.get("items") or []
    if not items:
        return None
    info = (items[0] or {}).get("volumeInfo") or {}
    found_title = info.get("title") or ""
    if main_title(str(found_title)) != main_title(title):
        return None
    authors = info.get("authors") or []
    found_author = ", ".join(str(name) for name in authors)
    if not authors_compatible(author, found_author):
        return None
    desc = info.get("description")
    if not isinstance(desc, str):
        return None
    return shorten(html_to_text(desc), DESCRIPTION_LIMIT)


def goodreads_book_url(book_id: str) -> str:
    return f"https://www.goodreads.com/book/show/{book_id}"


def openlibrary_search_url(title: str, author: str | None) -> str:
    params = {"title": title, "limit": "3"}
    if author:
        params["author"] = author
    return "https://openlibrary.org/search.json?" + urlencode(params)


def openlibrary_work_url(key: str) -> str:
    path = key if key.startswith("/") else "/" + key
    return "https://openlibrary.org" + path + ".json"


def google_books_url(title: str, author: str | None) -> str:
    query = f'intitle:"{title}"'
    if author:
        query += f' inauthor:"{author}"'
    return "https://www.googleapis.com/books/v1/volumes?" + urlencode(
        {
            "q": query,
            "maxResults": "1",
            "fields": "items/volumeInfo(title,authors,description)",
        }
    )


def autocomplete_url(title: str) -> str:
    return "https://www.goodreads.com/book/auto_complete?format=json&q=" + quote(title)


class DescriptionCache:
    def __init__(self, root: Path):
        self.root = root

    def _path(self, book_key: str) -> Path:
        import hashlib

        digest = hashlib.sha256(book_key.encode("utf-8")).hexdigest()
        return self.root / "descriptions" / digest[:2] / f"{digest}.json"

    def get(self, book_key: str) -> dict | None:
        path = self._path(book_key)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if data.get("book_key") != book_key:
            return None
        return data

    def put(self, book_key: str, description: str | None, source: str | None) -> None:
        path = self._path(book_key)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"book_key": book_key, "description": description, "source": source}
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)


def describe_book(book: Book, client, cache: DescriptionCache | None, *, use_cache: bool = True) -> None:
    key = book.identity()
    if use_cache and cache is not None:
        cached = cache.get(key)
        if cached is not None:
            book.description = cached.get("description")
            book.description_source = cached.get("source")
            return

    text, source, definitive = _lookup(book, client)
    book.description = text
    book.description_source = source
    if definitive and cache is not None:
        cache.put(key, text, source)


def _lookup(book: Book, client) -> tuple[str | None, str | None, bool]:
    """Return description, source, and whether every attempted source answered."""
    transport_error = False
    answered = False

    if book.book_id and book.book_id.isdigit():
        try:
            response = client.get(goodreads_book_url(book.book_id))
            answered = True
            text = extract_goodreads_description(response.body)
            if text:
                return text, "goodreads", True
        except HttpError:
            transport_error = True

    try:
        text = _openlibrary(book, client)
        answered = True
        if text:
            return text, "openlibrary", True
    except (HttpError, json.JSONDecodeError):
        transport_error = True

    if not getattr(client, "google_books_disabled", False):
        try:
            response = client.get(google_books_url(book.title, book.author))
            answered = True
            payload = json.loads(response.body) if response.body else {}
            text = extract_google_books_description(payload, book.title, book.author)
            if text:
                return text, "googlebooks", True
        except (HttpError, json.JSONDecodeError):
            transport_error = True

    definitive = answered and not transport_error
    return None, None, definitive


def _openlibrary(book: Book, client) -> str | None:
    text = _openlibrary_once(book, client, include_author=True)
    if text or not book.author:
        return text
    return _openlibrary_once(book, client, include_author=False)


def _openlibrary_once(book: Book, client, *, include_author: bool) -> str | None:
    author = book.author if include_author else None
    response = client.get(openlibrary_search_url(book.title, author))
    payload = json.loads(response.body)
    docs = payload.get("docs") or []
    for doc in docs:
        found = doc.get("title") or ""
        if main_title(str(found)) != main_title(book.title):
            continue
        names = doc.get("author_name") or []
        found_author = ", ".join(str(name) for name in names)
        if not authors_compatible(book.author, found_author):
            continue
        key = doc.get("key")
        if not key:
            continue
        work = client.get(openlibrary_work_url(str(key)))
        return extract_openlibrary_description(json.loads(work.body))
    return None
