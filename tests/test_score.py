import json
import tempfile
import unittest
from pathlib import Path

from goodreads_taste_ranker.http import AuthError, error_message, redact
from goodreads_taste_ranker.records import Book
from goodreads_taste_ranker.score import (
    ENJOYMENT_CRITERIA,
    ScoreCache,
    build_payload,
    cache_key,
    endpoint_url,
    iter_payloads,
    parse_score_response,
    score_books,
)


class ScoreShapeTests(unittest.TestCase):
    def test_one_book_per_payload(self):
        books = [Book(title=f"Book {i}", author="Ada", book_id=str(i), description="A blurb") for i in range(3)]
        payloads = list(iter_payloads("clef-flash", "5 | Other | Ada", books))
        self.assertEqual(len(payloads), 3)
        seen = set()
        for book, payload in payloads:
            self.assertEqual(payload["model"], "clef-flash")
            self.assertEqual(payload["state"], "5 | Other | Ada")
            self.assertEqual(set(payload["questions"]), {"like", "enjoy"})
            self.assertEqual(payload["questions"]["like"]["type"], "noul")
            self.assertEqual(payload["questions"]["enjoy"]["type"], "score")
            self.assertEqual(payload["questions"]["enjoy"]["criteria"], ENJOYMENT_CRITERIA)
            instructions = payload["questions"]["like"]["instructions"]
            self.assertIn("would rate it 4 or 5 stars:", instructions)
            self.assertIn(f'"{book.title}" by Ada. Description: A blurb', instructions)
            seen.add(book.title)
            encoded = json.dumps(payload["questions"])
            for other in books:
                if other.title != book.title:
                    self.assertNotIn(other.title, encoded)
            self.assertNotIn("api_key", encoded)
        self.assertEqual(seen, {"Book 0", "Book 1", "Book 2"})

    def test_missing_description_is_explicit(self):
        payload = build_payload("clef-flash", "ratings", Book(title="Bare", author=None))
        self.assertIn("Description: (none available)", payload["questions"]["like"]["instructions"])
        self.assertIn("by Unknown", payload["questions"]["enjoy"]["instructions"])

    def test_parse_noul_and_score(self):
        parsed = parse_score_response(
            {
                "model": "clef-flash",
                "answers": {
                    "like": {"type": "noul", "noul": 0.794},
                    "enjoy": {
                        "type": "score",
                        "score": 3.4,
                        "probabilities": {"3": 0.6, "4": 0.3},
                        "legend": {"3": "probably will like it (about 4 stars)"},
                    },
                },
            }
        )
        self.assertEqual(parsed["score"], 0.794)
        self.assertEqual(parsed["enjoyment_score"], 3.4)
        self.assertEqual(parsed["enjoyment_label"], "probably will like it (about 4 stars)")

    def test_score_label_does_not_use_bankers_rounding(self):
        parsed = parse_score_response(
            {"answers": {"like": {"noul": 0.1}, "enjoy": {"score": 2.5}}}
        )
        self.assertEqual(parsed["enjoyment_label"], "probably will like it (about 4 stars)")

    def test_error_payload(self):
        with self.assertRaises(Exception):
            parse_score_response({"error": {"message": "nope", "code": "400"}})

    def test_endpoint_url(self):
        self.assertEqual(
            endpoint_url("https://api.earthruntime.com/v1"),
            "https://api.earthruntime.com/v1/systemone",
        )
        self.assertEqual(
            endpoint_url("https://example.test/v1/systemone/"),
            "https://example.test/v1/systemone",
        )

    def test_cache_key_changes_with_profile_model_and_prompt(self):
        base = cache_key("b:1", "profile", "clef-flash", "1")
        self.assertNotEqual(base, cache_key("b:1", "other", "clef-flash", "1"))
        self.assertNotEqual(base, cache_key("b:1", "profile", "clef", "1"))
        self.assertNotEqual(base, cache_key("b:1", "profile", "clef-flash", "2"))
        self.assertEqual(base, cache_key("b:1", "profile", "clef-flash", "1"))


class CacheAndRedactTests(unittest.TestCase):
    def test_score_cache_round_trip_and_rerun(self):
        calls = []

        def post(payload):
            calls.append(payload)
            self.assertEqual(len(payload["questions"]), 2)
            return {"model": "clef-flash", "answers": {"like": {"noul": 0.5}, "enjoy": {"score": 2}}}

        books = [
            Book(title="One", author="Ada", book_id="1"),
            Book(title="Two", author="Ada", book_id="2"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            cache = ScoreCache(Path(tmp))
            score_books(
                books,
                model="clef-flash",
                state="ratings",
                profile_hash="hash",
                prompt_version="1",
                cache=cache,
                post_json=post,
                concurrency=2,
            )
            self.assertEqual(len(calls), 2)
            self.assertEqual(books[0].score_status, "scored")
            self.assertEqual(books[1].score, 0.5)
            calls.clear()
            for book in books:
                book.score = None
                book.score_status = "unscored"
            score_books(
                books,
                model="clef-flash",
                state="ratings",
                profile_hash="hash",
                cache=cache,
                prompt_version="1",
                post_json=post,
                concurrency=1,
            )
            self.assertEqual(calls, [])
            self.assertEqual({book.score_status for book in books}, {"cached"})

    def test_auth_error_stops_the_batch(self):
        def post(_payload):
            raise AuthError("HTTP 401: Invalid API key.")

        books = [Book(title="One", author="Ada", book_id="1")]
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(AuthError):
                score_books(
                    books,
                    model="clef-flash",
                    state="ratings",
                    profile_hash="hash",
                    prompt_version="1",
                    cache=ScoreCache(Path(tmp)),
                    post_json=post,
                    concurrency=1,
                )

    def test_redact_strips_bearer_and_env(self):
        secret = "test-key-not-real"
        text = redact(f"Authorization: Bearer {secret} EARTHRUNTIME_API_KEY={secret}", secret)
        self.assertNotIn(secret, text)
        self.assertIn("[REDACTED]", text)
        message = error_message(401, '{"error":{"message":"Invalid API key."}}', secret)
        self.assertNotIn(secret, message)
        self.assertIn("HTTP 401", message)
        self.assertIn("Invalid API key.", message)


if __name__ == "__main__":
    unittest.main()
