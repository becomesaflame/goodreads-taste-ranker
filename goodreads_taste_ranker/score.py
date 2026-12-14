"""Score one to-read book per request.

Batching several books into one clef-flash call changed their probabilities
in a working prototype (a book scored 0.794 alone and 0.612 in a batch). Each
request here asks about a single book, with the same ratings profile, so the
probabilities stay comparable. A noul question is the ranking score. A score
question is a secondary 0–4 enjoyment level.
"""

from __future__ import annotations

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from goodreads_taste_ranker.http import AuthError, redact
from goodreads_taste_ranker.records import Book
from goodreads_taste_ranker.textutil import clean_inline, shorten

PROMPT_VERSION = "1"
DEFAULT_MODEL = "clef-flash"
DEFAULT_BASE_URL = "https://api.earthruntime.com/v1"

ENJOYMENT_CRITERIA = [
    "will dislike it (1-2 stars)",
    "probably will not like it (about 3 stars)",
    "mixed or unsure",
    "probably will like it (about 4 stars)",
    "will love it (5 stars)",
]


class ScoreError(Exception):
    pass


def endpoint_url(base_url: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        base = DEFAULT_BASE_URL
    if base.endswith("/systemone"):
        return base
    return base + "/systemone"


def book_clause(title: str, author: str | None, description: str | None) -> str:
    desc = clean_inline(description, "(none available)")
    who = clean_inline(author, "Unknown")
    name = clean_inline(title, "Unknown title")
    return f'"{name}" by {who}. Description: {desc}'


def build_questions(book: Book) -> dict:
    item = book_clause(book.title, book.author, shorten(book.description, 500))
    return {
        "like": {
            "type": "noul",
            "instructions": (
                "Based on the reader's ratings in the state, the reader will like "
                f"this book and would rate it 4 or 5 stars: {item}"
            ),
        },
        "enjoy": {
            "type": "score",
            "instructions": (
                "Based on the reader's ratings in the state, how much will the "
                f"reader enjoy this book: {item}"
            ),
            "criteria": list(ENJOYMENT_CRITERIA),
        },
    }


def build_payload(model: str, state: str, book: Book) -> dict:
    return {"model": model, "state": state, "questions": build_questions(book)}


def iter_payloads(model: str, state: str, books: list[Book]):
    for book in books:
        yield book, build_payload(model, state, book)


def cache_key(book_key: str, profile_hash: str, model: str, prompt_version: str) -> str:
    raw = f"{prompt_version}\n{model}\n{profile_hash}\n{book_key}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def parse_score_response(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ScoreError("score response was not a JSON object")
    if "answers" not in payload and "error" in payload:
        err = payload.get("error")
        if isinstance(err, dict):
            message = str(err.get("message") or err.get("code") or "model error")
        else:
            message = str(err)
        raise ScoreError(message)
    answers = payload.get("answers")
    if not isinstance(answers, dict):
        raise ScoreError("response missing answers")
    like = answers.get("like") or {}
    if not isinstance(like, dict):
        raise ScoreError("response missing noul answer")
    noul = like.get("noul", like.get("probability"))
    if noul is None and like.get("type") == "boolean":
        noul = like.get("probability")
    if noul is None:
        raise ScoreError("response missing noul probability")
    enjoy = answers.get("enjoy") if isinstance(answers.get("enjoy"), dict) else {}
    enjoyment = enjoy.get("score") if enjoy else None
    return {
        "score": _clean_number(noul),
        "enjoyment_score": None if enjoyment is None else _clean_number(enjoyment),
        "enjoyment_label": _enjoyment_label(enjoy),
        "enjoyment_probabilities": enjoy.get("probabilities") if enjoy else None,
        "response_model": payload.get("model"),
    }


def _clean_number(value) -> float:
    number = float(value)
    return round(number, 8)


def _enjoyment_label(enjoy: dict) -> str | None:
    if not enjoy or enjoy.get("score") is None:
        return None
    score = float(enjoy["score"])
    # Half away from zero, not Python's bankers' round (round(1.5) == 2, round(2.5) == 2).
    index = int(score + 0.5) if score >= 0 else int(score - 0.5)
    index = max(0, min(len(ENJOYMENT_CRITERIA) - 1, index))
    legend = enjoy.get("legend")
    if isinstance(legend, dict) and str(index) in legend and legend[str(index)]:
        return str(legend[str(index)])
    return ENJOYMENT_CRITERIA[index]


def apply_score(book: Book, parsed: dict) -> None:
    book.score = parsed.get("score")
    book.enjoyment_score = parsed.get("enjoyment_score")
    book.enjoyment_label = parsed.get("enjoyment_label")
    book.enjoyment_probabilities = parsed.get("enjoyment_probabilities")
    book.score_error = None


class ScoreCache:
    def __init__(self, root: Path):
        self.root = root

    def _path(self, key: str) -> Path:
        return self.root / "scores" / key[:2] / f"{key}.json"

    def get(self, key: str) -> dict | None:
        path = self._path(key)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if data.get("cache_key") != key or "score" not in data:
            return None
        return data

    def put(self, key: str, record: dict) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        body = dict(record)
        body["cache_key"] = key
        _atomic_json(path, body)


def score_books(
    books: list[Book],
    *,
    model: str,
    state: str,
    profile_hash: str,
    prompt_version: str,
    cache: ScoreCache,
    post_json,
    concurrency: int,
    log=None,
) -> None:
    """Score each book with its own request. ``post_json(payload)`` returns a dict."""
    if not books:
        return
    workers = max(1, min(concurrency, len(books)))
    done = 0
    lock = threading.Lock()
    stop = threading.Event()
    fatal: list[BaseException] = []

    def work(book: Book) -> None:
        nonlocal done
        if stop.is_set():
            return
        key = cache_key(book.identity(), profile_hash, model, prompt_version)
        cached = cache.get(key)
        if cached:
            apply_score(book, cached)
            book.score_status = "cached"
        else:
            payload = build_payload(model, state, book)
            try:
                response = post_json(payload)
                parsed = parse_score_response(response)
            except AuthError:
                stop.set()
                raise
            except Exception as exc:
                book.score_status = "error"
                book.score_error = redact(str(exc))[:300]
                parsed = None
            if parsed is not None:
                apply_score(book, parsed)
                book.score_status = "scored"
                cache.put(
                    key,
                    {
                        "book_key": book.identity(),
                        "profile_hash": profile_hash,
                        "model": model,
                        "prompt_version": prompt_version,
                        "score": parsed["score"],
                        "enjoyment_score": parsed["enjoyment_score"],
                        "enjoyment_label": parsed["enjoyment_label"],
                        "enjoyment_probabilities": parsed["enjoyment_probabilities"],
                        "response_model": parsed.get("response_model"),
                    },
                )
        with lock:
            done += 1
            current = done
        if log:
            log(f"scored {current}/{len(books)} {book.title}")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(work, book) for book in books]
        for future in as_completed(futures):
            try:
                future.result()
            except AuthError as exc:
                fatal.append(exc)
                stop.set()
    if fatal:
        raise fatal[0]


def _atomic_json(path: Path, payload: dict) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
