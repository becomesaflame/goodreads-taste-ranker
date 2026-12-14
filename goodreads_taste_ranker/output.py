"""Write the ranked shelf as JSON, CSV, and Markdown."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from goodreads_taste_ranker.profile import format_rating
from goodreads_taste_ranker.records import Book

COLUMNS = [
    "rank",
    "goodreads_book_id",
    "goodreads_review_id",
    "title",
    "author",
    "score",
    "enjoyment_score",
    "enjoyment_label",
    "also_on_read_shelf",
    "included_in_ranking",
    "user_rating",
    "description",
    "description_source",
    "score_status",
    "score_error",
]


def book_row(book: Book) -> dict:
    return {
        "rank": book.rank,
        "goodreads_book_id": book.book_id,
        "goodreads_review_id": book.review_id,
        "title": book.title,
        "author": book.author,
        "score": book.score,
        "enjoyment_score": book.enjoyment_score,
        "enjoyment_label": book.enjoyment_label,
        "enjoyment_probabilities": book.enjoyment_probabilities,
        "also_on_read_shelf": book.also_on_read_shelf,
        "included_in_ranking": book.included_in_ranking,
        "user_rating": book.user_rating,
        "description": book.description,
        "description_source": book.description_source,
        "score_status": book.score_status,
        "score_error": book.score_error,
    }


def write_outputs(directory: Path, payload: dict, books: list[Book]) -> dict[str, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    document = dict(payload)
    document["books"] = [book_row(book) for book in books]
    json_path = directory / "ranked.json"
    csv_path = directory / "ranked.csv"
    md_path = directory / "ranked.md"
    json_path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _write_csv(csv_path, books)
    md_path.write_text(render_markdown(document, books), encoding="utf-8")
    return {"json": json_path, "csv": csv_path, "markdown": md_path}


def _write_csv(path: Path, books: list[Book]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for book in books:
            writer.writerow({column: _csv_value(column, book) for column in COLUMNS})


def _csv_value(column: str, book: Book):
    row = book_row(book)
    value = row.get(column)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if column == "score":
            return f"{value:.6f}"
        if column == "user_rating":
            return format_rating(value)
        return f"{value:.4f}"
    return value


def render_markdown(document: dict, books: list[Book]) -> str:
    lines: list[str] = []
    user_id = document.get("user_id", "")
    lines.append(f"# Want to read, ranked for Goodreads user {user_id}")
    lines.append("")
    if document.get("dry_run"):
        lines.append(
            "Scores were not computed. This file lists the shelf only "
            "(dry run, the model was not called)."
        )
        lines.append("")
    profile = document.get("profile") or {}
    lines.append(
        f"Profile: {profile.get('used_count', 0)} of {profile.get('rated_count', 0)} "
        f"rated books ({profile.get('estimated_tokens', 0)} estimated tokens, "
        f"model `{document.get('model', '')}`)."
    )
    if profile.get("truncated"):
        lines.append("")
        lines.append("The ratings profile was shortened to fit the model input limit.")
    fetch = document.get("fetch") or {}
    for key, label in (("to_read", "To-read"), ("read", "Read")):
        info = fetch.get(key) or {}
        expected = info.get("expected")
        fetched = info.get("fetched")
        if expected is None:
            lines.append(f"{label} shelf: fetched {fetched} books; Goodreads did not show a shelf count.")
        elif info.get("incomplete"):
            lines.append(
                f"**{label} shelf looks incomplete: fetched {fetched} of {expected}.** "
                "The ranked list may be missing books."
            )
        else:
            lines.append(f"{label} shelf: fetched {fetched} of {expected}.")
    lines.append("")
    ranked = [book for book in books if book.included_in_ranking]
    excluded = [book for book in books if not book.included_in_ranking]
    lines.append("## Ranking")
    lines.append("")
    lines.append(_table(ranked, include_rank=True))
    if excluded:
        lines.append("")
        lines.append("## Already on the read shelf")
        lines.append("")
        lines.append("These are excluded from the ranking. Pass `--include-read` to score them with the others.")
        lines.append("")
        lines.append(_table(excluded, include_rank=False))
    lines.append("")
    return "\n".join(lines)


def _table(books: list[Book], *, include_rank: bool) -> str:
    if not books:
        return "_None._"
    header = ["Rank", "Book ID", "Title", "Author", "Score", "Enjoyment", "Your rating"]
    if not include_rank:
        header = ["Book ID", "Title", "Author", "Your rating"]
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    for book in books:
        title = _cell(book.title)
        author = _cell(book.author)
        book_id = _cell(book.book_id)
        if include_rank:
            score = "" if book.score is None else f"{book.score:.4f}"
            enjoy = "" if book.enjoyment_score is None else f"{book.enjoyment_score:.2f}"
            yours = "" if book.user_rating is None else format_rating(book.user_rating)
            rank = "" if book.rank is None else str(book.rank)
            lines.append(
                f"| {rank} | {book_id} | {title} | {author} | {score} | {enjoy} | {yours} |"
            )
        else:
            yours = "" if book.user_rating is None else format_rating(book.user_rating)
            lines.append(f"| {book_id} | {title} | {author} | {yours} |")
    return "\n".join(lines)


def _cell(value: str | None) -> str:
    text = (value or "").replace("\n", " ").replace("|", "\\|")
    return text
