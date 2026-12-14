"""Build the clef-flash state from rated books.

A normal shelf fits well under the 16K input limit. If it does not, drop the
lowest-signal ratings first (closest to 3 stars) and leave a one-line summary
of what was omitted. Extreme ratings are the ones that distinguish taste.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from goodreads_taste_ranker.records import Book

# Leave headroom for the per-book question under clef-flash's 16384-token input.
DEFAULT_MAX_PROFILE_TOKENS = 10000


@dataclass
class Profile:
    text: str
    profile_hash: str
    estimated_tokens: int
    rated_count: int
    used_count: int
    omitted_count: int
    truncated: bool
    omitted_by_rating: dict[str, int] = field(default_factory=dict)
    used_ids: list[str] = field(default_factory=list)


def estimate_tokens(text: str) -> int:
    """Rough token estimate. About four characters per English token."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def format_rating(rating: float) -> str:
    if abs(rating - round(rating)) < 0.01:
        return str(int(round(rating)))
    return f"{rating:.1f}"


def build_profile(books: list[Book], max_tokens: int = DEFAULT_MAX_PROFILE_TOKENS) -> Profile:
    max_tokens = max(1, int(max_tokens))
    rated = _deduped_rated(books)
    rated_count = len(rated)
    if not rated:
        text = "This reader has no star ratings on the read shelf."
        return _finish(text, rated_count, [], {}, truncated=False)

    # Highest-signal ratings first, so a short budget keeps 1s and 5s.
    # Stop at the first row that does not fit so a shorter, less useful
    # rating cannot take the slot of a 1-star or 5-star row.
    ordered = sorted(rated, key=_drop_priority, reverse=True)
    full_tokens = estimate_tokens(_render(ordered, []))
    # Leave room for the one-line omission summary when the full list does not fit.
    summary_reserve = 36
    budget = max_tokens
    if full_tokens > max_tokens and max_tokens > summary_reserve + 16:
        budget = max_tokens - summary_reserve
    kept: list[Book] = []
    for book in ordered:
        if estimate_tokens(_render(kept + [book], [])) <= budget:
            kept.append(book)
        else:
            break
    kept_ids = {book.identity() for book in kept}
    omitted = [book for book in ordered if book.identity() not in kept_ids]
    # The omission line is included only when it still fits. Dropping a
    # high-signal row to make room for that line would throw away the ratings
    # the budget was spent to keep.
    text = _render(kept, omitted)
    if estimate_tokens(text) > max_tokens:
        text = _render(kept, [])
    if estimate_tokens(text) > max_tokens:
        lines = [line for line in text.split("\n") if line]
        chosen: list[str] = []
        for line in lines:
            trial = "\n".join(chosen + [line])
            if estimate_tokens(trial) > max_tokens:
                break
            chosen.append(line)
        text = "\n".join(chosen) if chosen else lines[0][: max_tokens * 4]
        kept = [
            book
            for book in kept
            if f"{format_rating(book.rating or 0)} | {book.title} |" in text
        ]
        kept_ids = {book.identity() for book in kept}
        omitted = [book for book in ordered if book.identity() not in kept_ids]

    omitted_by_rating: dict[str, int] = {}
    for book in omitted:
        label = format_rating(book.rating or 0)
        omitted_by_rating[label] = omitted_by_rating.get(label, 0) + 1
    return _finish(
        text,
        rated_count,
        kept,
        omitted_by_rating,
        truncated=bool(omitted),
    )


def _deduped_rated(books: list[Book]) -> list[Book]:
    chosen: dict[str, Book] = {}
    for book in books:
        if book.rating is None or not (0 < book.rating <= 5):
            continue
        if not book.title:
            continue
        chosen.setdefault(book.identity(), book)
    return list(chosen.values())


def _drop_priority(book: Book) -> tuple:
    """Smaller tuples are dropped first. 3-star ratings go before 1s and 5s."""
    rating = book.rating or 0
    return (abs(rating - 3.0), rating, book.title.casefold(), book.identity())


def _display_key(book: Book) -> tuple:
    return (-(book.rating or 0), book.title.casefold(), book.identity())


def _render(kept: list[Book], omitted: list[Book]) -> str:
    lines = [
        "Ratings are stars out of 5. Each line: STARS | TITLE | AUTHOR.",
        "5 means the reader loved the book. 1 means the reader disliked it.",
    ]
    for book in sorted(kept, key=_display_key):
        author = book.author or "Unknown"
        lines.append(f"{format_rating(book.rating or 0)} | {book.title} | {author}")
    if omitted:
        buckets: dict[str, int] = {}
        for book in omitted:
            label = format_rating(book.rating or 0)
            buckets[label] = buckets.get(label, 0) + 1
        parts = [f"{count} at {stars} stars" for stars, count in sorted(buckets.items())]
        lines.append(
            "Omitted lower-signal ratings to fit the context limit: " + ", ".join(parts) + "."
        )
    return "\n".join(lines)


def _finish(
    text: str,
    rated_count: int,
    kept: list[Book],
    omitted_by_rating: dict[str, int],
    truncated: bool,
) -> Profile:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return Profile(
        text=text,
        profile_hash=digest,
        estimated_tokens=estimate_tokens(text),
        rated_count=rated_count,
        used_count=len(kept),
        omitted_count=sum(omitted_by_rating.values()),
        truncated=truncated,
        omitted_by_rating=omitted_by_rating,
        used_ids=[book.identity() for book in kept],
    )
