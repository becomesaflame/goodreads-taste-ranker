"""Shelf records. Scores are filled in later, one book at a time."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Book:
    title: str
    author: str | None = None
    book_id: str | None = None
    review_id: str | None = None
    author_id: str | None = None
    rating: float | None = None
    rating_conflict: bool = False
    also_on_read_shelf: bool = False
    user_rating: float | None = None
    score: float | None = None
    enjoyment_score: float | None = None
    enjoyment_label: str | None = None
    enjoyment_probabilities: dict | None = None
    description: str | None = None
    description_source: str | None = None
    score_status: str = "unscored"
    score_error: str | None = None
    rank: int | None = None
    included_in_ranking: bool = True

    def identity(self) -> str:
        if self.book_id:
            return f"b:{self.book_id}"
        if self.review_id:
            return f"r:{self.review_id}"
        return f"t:{(self.title or '').casefold()}|{(self.author or '').casefold()}"


SHELF_FIELDS = (
    "title",
    "author",
    "book_id",
    "review_id",
    "author_id",
    "rating",
    "rating_conflict",
)


def shelf_record(book: Book) -> dict:
    return {name: getattr(book, name) for name in SHELF_FIELDS}


def book_from_shelf_record(data: dict) -> Book:
    kwargs = {name: data.get(name) for name in SHELF_FIELDS}
    if kwargs.get("rating") is not None:
        kwargs["rating"] = float(kwargs["rating"])
    return Book(**kwargs)


class BookIndex:
    """Dedupe a shelf by book id, then review id."""

    def __init__(self) -> None:
        self.books: list[Book] = []
        self.by_book: dict[str, Book] = {}
        self.by_review: dict[str, Book] = {}

    def add(self, book: Book) -> None:
        existing = None
        if book.book_id and book.book_id in self.by_book:
            existing = self.by_book[book.book_id]
        elif book.review_id and book.review_id in self.by_review:
            existing = self.by_review[book.review_id]
        if existing is None:
            self.books.append(book)
            existing = book
        else:
            merge_book(existing, book)
        self._index(existing)

    def _index(self, book: Book) -> None:
        if book.book_id:
            self.by_book[book.book_id] = book
        if book.review_id:
            self.by_review[book.review_id] = book


def merge_book(dst: Book, src: Book) -> None:
    for name in ("book_id", "review_id", "author_id", "author"):
        if not getattr(dst, name) and getattr(src, name):
            setattr(dst, name, getattr(src, name))
    if src.title and (not dst.title or len(src.title) > len(dst.title)):
        dst.title = src.title
    if dst.rating is None and src.rating is not None:
        dst.rating = src.rating
    elif (
        dst.rating is not None
        and src.rating is not None
        and abs(dst.rating - src.rating) > 0.01
    ):
        dst.rating_conflict = True
