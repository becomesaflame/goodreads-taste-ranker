"""Order the to-read shelf by the per-book like probability."""

from __future__ import annotations

from goodreads_taste_ranker.records import Book
from goodreads_taste_ranker.textutil import norm_text


def annotate_already_read(to_read: list[Book], read: list[Book]) -> int:
    """Flag to-read rows that are the same Goodreads book as a read-shelf row.

    Title matching is only used when the to-read row has no book id. Two
    editions with different book ids stay distinct.
    """
    by_id = {book.book_id: book for book in read if book.book_id}
    by_title: dict[tuple[str, str], Book] = {}
    for book in read:
        by_title.setdefault((norm_text(book.title), norm_text(book.author)), book)
    matched = 0
    for book in to_read:
        other = by_id.get(book.book_id) if book.book_id else None
        if other is None and not book.book_id:
            other = by_title.get((norm_text(book.title), norm_text(book.author)))
        if other is None:
            book.also_on_read_shelf = False
            book.user_rating = None
            continue
        book.also_on_read_shelf = True
        book.user_rating = other.rating
        matched += 1
    return matched


def rank_books(books: list[Book], *, include_read: bool) -> list[Book]:
    """Return books ordered for output and assign ranks.

    Already-read books are left unranked unless ``include_read`` is set.
    Missing scores sort after real scores and are not ranked. A score of 0
    is a real score.
    """

    def sort_key(book: Book):
        included = include_read or not book.also_on_read_shelf
        missing = book.score is None
        score = book.score if book.score is not None else 0.0
        enjoy = book.enjoyment_score if book.enjoyment_score is not None else -1.0
        return (
            0 if included else 1,
            1 if missing else 0,
            -score,
            -enjoy,
            book.title.casefold(),
            book.book_id or book.review_id or "",
        )

    ordered = sorted(books, key=sort_key)
    next_rank = 1
    for book in ordered:
        book.included_in_ranking = bool(include_read or not book.also_on_read_shelf)
        if book.included_in_ranking and book.score is not None:
            book.rank = next_rank
            next_rank += 1
        else:
            book.rank = None
    return ordered
