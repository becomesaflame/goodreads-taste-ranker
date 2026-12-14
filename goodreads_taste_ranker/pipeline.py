"""Fetch both shelves, score the to-read list, and write the ranked files."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from goodreads_taste_ranker.describe import DescriptionCache, autocomplete_url, describe_book
from goodreads_taste_ranker.http import AuthError, HttpClient, HttpError
from goodreads_taste_ranker.output import write_outputs
from goodreads_taste_ranker.profile import Profile, build_profile
from goodreads_taste_ranker.rank import annotate_already_read, rank_books
from goodreads_taste_ranker.records import book_from_shelf_record, shelf_record
from goodreads_taste_ranker.score import (
    DEFAULT_MODEL,
    ENJOYMENT_CRITERIA,
    ScoreCache,
    endpoint_url,
    score_books,
)
from goodreads_taste_ranker.widget import (
    WIDGET_PARSER_VERSION,
    HarvestResult,
    fill_missing_book_ids,
    harvest_shelf,
    parse_shelf_counts,
    parse_widget,
    profile_url,
    widget_blocked,
    widget_url,
    fresh_widget_id,
)

_PLACEHOLDER_KEYS = {
    "",
    "your_key_here",
    "replace-me",
    "changeme",
    "xxx",
}


class UsageError(Exception):
    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def run(args) -> int:
    if getattr(args, "limit", None) is not None and args.limit < 1:
        raise UsageError("--limit must be a positive integer")
    user_id = _require_slug(args.user_id, "user id", digits=True)
    to_read_shelf = _require_slug(args.to_read_shelf, "to-read shelf")
    read_shelf = _require_slug(args.read_shelf, "read shelf")
    out_dir = Path(args.out)
    cache_dir = Path(args.cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)

    client = HttpClient(timeout=args.timeout, retries=args.retries, goodreads_delay=args.delay)
    counts = _load_shelf_counts(client, user_id)

    read_result = _load_or_fetch_shelf(
        client,
        cache_dir,
        user_id,
        read_shelf,
        counts.get(read_shelf),
        refresh=args.refresh_shelves,
        max_requests=args.max_widget_requests,
        stall_limit=args.stall_limit,
    )
    to_read_result = _load_or_fetch_shelf(
        client,
        cache_dir,
        user_id,
        to_read_shelf,
        counts.get(to_read_shelf),
        refresh=args.refresh_shelves,
        max_requests=args.max_widget_requests,
        stall_limit=args.stall_limit,
    )
    _report_shelf(read_shelf, read_result)
    _report_shelf(to_read_shelf, to_read_result)

    profile = build_profile(read_result.books, max_tokens=args.max_profile_tokens)
    profile_path = cache_dir / "profiles" / f"{profile.profile_hash}.txt"
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    profile_path.write_text(profile.text, encoding="utf-8")
    log(
        f"profile: {profile.used_count}/{profile.rated_count} rated books, "
        f"~{profile.estimated_tokens} tokens"
        + (" (truncated)" if profile.truncated else "")
    )
    if profile.rated_count == 0:
        log("WARNING: no rated books were found on the read shelf. Scores will have no taste signal.")

    overlap = annotate_already_read(to_read_result.books, read_result.books)
    if overlap:
        log(f"{overlap} to-read books are also on the {read_shelf} shelf")

    chosen = _books_to_score(to_read_result.books, include_read=args.include_read, limit=args.limit)
    chosen_ids = {id(book) for book in chosen}
    for book in to_read_result.books:
        if id(book) in chosen_ids:
            continue
        if book.also_on_read_shelf and not args.include_read:
            book.score_status = "skipped-already-read"
        else:
            book.score_status = "not-scored"

    if args.dry_run:
        for book in chosen:
            book.score_status = "dry-run"
        ranked = rank_books(to_read_result.books, include_read=args.include_read)
        paths = _emit(
            args,
            out_dir,
            user_id,
            to_read_shelf,
            read_shelf,
            profile,
            read_result,
            to_read_result,
            ranked,
            dry_run=True,
        )
        _print_summary(paths, ranked, dry_run=True)
        return 0

    api_key = _api_key(args)
    if not api_key:
        log(
            "EARTHRUNTIME_API_KEY is not set. Refusing to call the model. "
            "Put the key in the environment or a gitignored .env file, or pass --dry-run "
            "to write an unscored shelf list."
        )
        return 2

    if not args.no_descriptions:
        _describe(chosen, client, DescriptionCache(cache_dir), refresh=args.refresh_descriptions)
    else:
        for book in chosen:
            book.description = None
            book.description_source = None

    endpoint = endpoint_url(args.base_url)
    model = args.model or DEFAULT_MODEL

    def post_json(payload: dict) -> dict:
        response = client.post_json(endpoint, payload, api_key)
        try:
            return json.loads(response.body)
        except json.JSONDecodeError as exc:
            raise HttpError("model response was not JSON") from exc

    try:
        score_books(
            chosen,
            model=model,
            state=profile.text,
            profile_hash=profile.profile_hash,
            prompt_version=args.prompt_version,
            cache=ScoreCache(cache_dir),
            post_json=post_json,
            concurrency=args.concurrency,
            log=log,
        )
    except AuthError as exc:
        log(str(exc))
        log("The model rejected the API key. Nothing was written to the output directory.")
        return 2

    ranked = rank_books(to_read_result.books, include_read=args.include_read)
    paths = _emit(
        args,
        out_dir,
        user_id,
        to_read_shelf,
        read_shelf,
        profile,
        read_result,
        to_read_result,
        ranked,
        dry_run=False,
    )
    errors = sum(1 for book in ranked if book.score_status == "error")
    _print_summary(paths, ranked, dry_run=False)
    return 1 if errors else 0


def _books_to_score(books, *, include_read: bool, limit: int | None):
    chosen = [book for book in books if include_read or not book.also_on_read_shelf]
    chosen.sort(key=lambda book: (book.title.casefold(), book.identity()))
    if limit is not None:
        return chosen[:limit]
    return chosen


def _describe(books, client, cache: DescriptionCache, *, refresh: bool) -> None:
    found = 0
    for index, book in enumerate(books, start=1):
        describe_book(book, client, cache, use_cache=not refresh)
        if book.description:
            found += 1
        if index == 1 or index == len(books) or index % 25 == 0:
            log(f"descriptions {index}/{len(books)} ({found} found)")


def _emit(
    args,
    out_dir,
    user_id,
    to_read_shelf,
    read_shelf,
    profile: Profile,
    read_result: HarvestResult,
    to_read_result: HarvestResult,
    ranked,
    *,
    dry_run: bool,
):
    scored = sum(1 for book in ranked if book.score_status == "scored")
    cached = sum(1 for book in ranked if book.score_status == "cached")
    errors = sum(1 for book in ranked if book.score_status == "error")
    payload = {
        "user_id": user_id,
        "model": args.model or DEFAULT_MODEL,
        "base_url": endpoint_url(args.base_url),
        "prompt_version": args.prompt_version,
        "to_read_shelf": to_read_shelf,
        "read_shelf": read_shelf,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "include_read": bool(args.include_read),
        "dry_run": dry_run,
        "profile": {
            "rated_count": profile.rated_count,
            "used_count": profile.used_count,
            "omitted_count": profile.omitted_count,
            "estimated_tokens": profile.estimated_tokens,
            "truncated": profile.truncated,
            "profile_hash": profile.profile_hash,
            "omitted_by_rating": profile.omitted_by_rating,
        },
        "fetch": {
            "to_read": _harvest_meta(to_read_result),
            "read": _harvest_meta(read_result),
        },
        "scoring": {
            "scored": scored,
            "cached": cached,
            "errors": errors,
        },
        "enjoyment_criteria": [
            {"score": index, "label": label} for index, label in enumerate(ENJOYMENT_CRITERIA)
        ],
    }
    return write_outputs(out_dir, payload, ranked)


def _print_summary(paths, ranked, *, dry_run: bool) -> None:
    ranked_rows = [book for book in ranked if book.rank is not None]
    print(f"wrote {paths['json']}")
    print(f"wrote {paths['csv']}")
    print(f"wrote {paths['markdown']}")
    if dry_run:
        print(f"{len(ranked)} to-read books listed, none scored (dry run).")
        return
    print(f"ranked {len(ranked_rows)} books.")
    for book in ranked_rows[:5]:
        score = "" if book.score is None else f"{book.score:.4f}"
        print(f"  {book.rank}. {score}  {book.title}  ({book.book_id or 'no book id'})")


def _harvest_meta(result: HarvestResult) -> dict:
    return {
        "fetched": result.fetched_count,
        "expected": result.expected_count,
        "incomplete": result.incomplete,
        "requests": result.requests,
        "missing_book_ids": sum(1 for book in result.books if not book.book_id),
        "warnings": result.warnings,
    }


def _report_shelf(shelf: str, result: HarvestResult) -> None:
    if result.expected_count is None:
        log(
            f"{shelf}: fetched {result.fetched_count} books in {result.requests} widget requests "
            "(Goodreads did not show a shelf count)"
        )
    else:
        state = "INCOMPLETE" if result.incomplete else "complete"
        log(
            f"{shelf}: fetched {result.fetched_count}/{result.expected_count} ({state}) "
            f"in {result.requests} widget requests"
        )
    missing = sum(1 for book in result.books if not book.book_id)
    if missing:
        log(f"WARNING {shelf}: {missing} books have no Goodreads book id")
    for warning in result.warnings:
        log(f"WARNING {shelf}: {warning}")


def _load_shelf_counts(client: HttpClient, user_id: str) -> dict[str, int]:
    try:
        response = client.get(profile_url(user_id))
    except HttpError as exc:
        log(f"WARNING: could not read the public profile for shelf counts: {exc}")
        return {}
    return parse_shelf_counts(response.body)


def _load_or_fetch_shelf(
    client: HttpClient,
    cache_dir: Path,
    user_id: str,
    shelf: str,
    expected: int | None,
    *,
    refresh: bool,
    max_requests: int,
    stall_limit: int,
) -> HarvestResult:
    path = cache_dir / "shelves" / user_id / f"{shelf}.json"
    if not refresh:
        cached = _read_shelf_cache(path, user_id, shelf)
        if cached is not None:
            note = "incomplete cache" if cached.incomplete else "cache"
            log(f"{shelf}: using {note} ({cached.fetched_count} books). Pass --refresh-shelves to refetch.")
            return cached

    def fetch_page(sort: str, order: str, _index: int):
        response = client.get(widget_url(user_id, shelf, sort, order, fresh_widget_id()))
        if widget_blocked(response.body):
            raise HttpError(
                "Goodreads returned a sign-in page instead of the public custom widget"
            )
        return parse_widget(response.body)

    result = harvest_shelf(
        fetch_page,
        shelf=shelf,
        expected_count=expected,
        max_requests=max_requests,
        stall_limit=stall_limit,
        log=log,
    )
    missing = [book for book in result.books if not book.book_id]
    if missing:
        log(f"{shelf}: looking up book ids for {len(missing)} books without a cover id")

        def lookup(title: str):
            response = client.get(autocomplete_url(title))
            payload = json.loads(response.body)
            if not isinstance(payload, list):
                return []
            return payload

        fill_missing_book_ids(result.books, lookup)
    _write_shelf_cache(path, user_id, shelf, result)
    return result


def _read_shelf_cache(path: Path, user_id: str, shelf: str) -> HarvestResult | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if data.get("parser_version") != WIDGET_PARSER_VERSION:
        return None
    if data.get("user_id") != user_id or data.get("shelf") != shelf:
        return None
    books = [book_from_shelf_record(item) for item in data.get("books") or []]
    return HarvestResult(
        books=books,
        expected_count=data.get("expected_count"),
        requests=int(data.get("requests") or 0),
        incomplete=bool(data.get("incomplete")),
        warnings=list(data.get("warnings") or []),
    )


def _write_shelf_cache(path: Path, user_id: str, shelf: str, result: HarvestResult) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "parser_version": WIDGET_PARSER_VERSION,
        "user_id": user_id,
        "shelf": shelf,
        "expected_count": result.expected_count,
        "requests": result.requests,
        "incomplete": result.incomplete,
        "warnings": result.warnings,
        "books": [shelf_record(book) for book in result.books],
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_dotenv(path: Path) -> None:
    import os

    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _require_slug(value: str, label: str, *, digits: bool = False) -> str:
    import re

    text = (value or "").strip()
    pattern = r"\d+" if digits else r"[A-Za-z0-9_-]+"
    if not re.fullmatch(pattern, text):
        expected = "digits" if digits else "letters, digits, '_' or '-'"
        raise UsageError(f"{label} must be {expected}, got {value!r}")
    return text


def _api_key(args) -> str:
    import os

    load_dotenv(Path(args.env_file))
    key = (os.environ.get("EARTHRUNTIME_API_KEY") or "").strip()
    if key in _PLACEHOLDER_KEYS:
        return ""
    return key
