"""Command-line entry point."""

from __future__ import annotations

import argparse
import sys

from goodreads_taste_ranker import __version__
from goodreads_taste_ranker.pipeline import UsageError, run
from goodreads_taste_ranker.profile import DEFAULT_MAX_PROFILE_TOKENS
from goodreads_taste_ranker.score import DEFAULT_BASE_URL, DEFAULT_MODEL, PROMPT_VERSION


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="goodreads-taste-ranker",
        description=(
            "Rank a Goodreads to-read shelf by how likely the reader is to like "
            "each book, using their own ratings and the clef-flash decision model."
        ),
    )
    parser.add_argument("--user-id", required=True, help="Numeric Goodreads user id")
    parser.add_argument("--to-read-shelf", default="to-read", help="Shelf to rank (default: to-read)")
    parser.add_argument("--read-shelf", default="read", help="Shelf of past ratings (default: read)")
    parser.add_argument("--out", default="results", help="Directory for ranked.json, ranked.csv, and ranked.md")
    parser.add_argument(
        "--cache-dir",
        default=".cache/goodreads-taste-ranker",
        help="Cache for shelves, descriptions, and scores",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Decision model name (default: clef-flash)")
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help="API origin. /systemone is appended if it is not already the last path segment.",
    )
    parser.add_argument("--prompt-version", default=PROMPT_VERSION, help="Cache-busting prompt version")
    parser.add_argument("--concurrency", type=int, default=4, help="Parallel score requests (default: 4)")
    parser.add_argument("--retries", type=int, default=4, help="Attempts per request (default: 4)")
    parser.add_argument("--delay", type=float, default=0.5, help="Seconds between Goodreads requests")
    parser.add_argument("--timeout", type=float, default=45, help="Per-request timeout in seconds")
    parser.add_argument(
        "--max-profile-tokens",
        type=int,
        default=DEFAULT_MAX_PROFILE_TOKENS,
        help="Approximate token budget for the ratings profile (default: 10000)",
    )
    parser.add_argument(
        "--max-widget-requests",
        type=int,
        default=60,
        help="Most widget requests per shelf (default: 60)",
    )
    parser.add_argument(
        "--stall-limit",
        type=int,
        default=4,
        help="Stop random sampling after this many samples in a row add nothing",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Score at most this many to-read books (alphabetical). The rest stay unscored.",
    )
    parser.add_argument(
        "--include-read",
        action="store_true",
        help="Score books that are also on the read shelf and include them in the ranking",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch shelves and write an unscored list. Does not call the model.",
    )
    parser.add_argument("--no-descriptions", action="store_true", help="Do not fetch book descriptions")
    parser.add_argument("--refresh-shelves", action="store_true", help="Ignore the shelf cache and refetch")
    parser.add_argument("--refresh-descriptions", action="store_true", help="Ignore cached descriptions")
    parser.add_argument("--env-file", default=".env", help="Optional .env file. Does not override existing variables.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else (0 if code is None else 1)
    try:
        return run(args)
    except UsageError as exc:
        print(str(exc), file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
