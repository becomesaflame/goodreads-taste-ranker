import csv
import json
import tempfile
import unittest
from pathlib import Path

from goodreads_taste_ranker.describe import (
    extract_goodreads_description,
    extract_google_books_description,
    extract_openlibrary_description,
)
from goodreads_taste_ranker.output import COLUMNS, write_outputs
from goodreads_taste_ranker.pipeline import load_dotenv
from goodreads_taste_ranker.records import Book


class DescribeTests(unittest.TestCase):
    def test_goodreads_description_html(self):
        html = """
        <div id="description" class="BookPageMetadataSection__description">
          <span class="Formatted">A <em>synthetic</em> blurb.<br />Second line.</span>
          <span class="Formatted"></span>
        </div>
        """
        self.assertEqual(extract_goodreads_description(html), "A synthetic blurb. Second line.")

    def test_openlibrary_description_shapes(self):
        self.assertEqual(extract_openlibrary_description({"description": "Plain text."}), "Plain text.")
        self.assertEqual(
            extract_openlibrary_description({"description": {"value": "From a work."}}),
            "From a work.",
        )

    def test_google_books_rejects_a_different_title(self):
        wrong = {"items": [{"volumeInfo": {"title": "Other", "authors": ["Ada"], "description": "Nope"}}]}
        right = {"items": [{"volumeInfo": {"title": "Lighthouse", "authors": ["Ada"], "description": "A beam."}}]}
        self.assertIsNone(extract_google_books_description(wrong, "Lighthouse", "Ada"))
        self.assertEqual(extract_google_books_description(right, "Lighthouse", "Ada"), "A beam.")


class OutputTests(unittest.TestCase):
    def test_json_csv_and_markdown(self):
        books = [
            Book(
                title="A | B",
                author="Ada",
                book_id="101",
                review_id="900",
                score=0.794123,
                enjoyment_score=3.4,
                enjoyment_label="probably will like it (about 4 stars)",
                description="Short blurb",
                description_source="goodreads",
                score_status="scored",
                rank=1,
                included_in_ranking=True,
            ),
            Book(
                title="Already",
                author="Ada",
                book_id="102",
                also_on_read_shelf=True,
                user_rating=5,
                included_in_ranking=False,
                score_status="skipped-already-read",
            ),
        ]
        payload = {
            "user_id": "42",
            "model": "clef-flash",
            "dry_run": False,
            "profile": {"used_count": 2, "rated_count": 2, "estimated_tokens": 30, "truncated": False},
            "fetch": {
                "to_read": {"fetched": 2, "expected": 2, "incomplete": False},
                "read": {"fetched": 2, "expected": 2, "incomplete": False},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            paths = write_outputs(Path(tmp), payload, books)
            document = json.loads(paths["json"].read_text(encoding="utf-8"))
            self.assertEqual(document["books"][0]["goodreads_book_id"], "101")
            self.assertEqual(document["books"][0]["score"], 0.794123)
            self.assertNotIn("EARTHRUNTIME_API_KEY", paths["json"].read_text(encoding="utf-8"))
            with paths["csv"].open(encoding="utf-8", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(list(rows[0].keys()), COLUMNS)
            self.assertEqual(rows[0]["goodreads_book_id"], "101")
            self.assertEqual(rows[0]["title"], "A | B")
            self.assertEqual(rows[0]["score"], "0.794123")
            self.assertEqual(rows[1]["also_on_read_shelf"], "true")
            self.assertEqual(rows[1]["rank"], "")
            markdown = paths["markdown"].read_text(encoding="utf-8")
            self.assertIn("A \\| B", markdown)
            self.assertIn("Already on the read shelf", markdown)
            self.assertIn("| 1 | 101 |", markdown)


class DotenvTests(unittest.TestCase):
    def test_loads_placeholder_without_overriding(self):
        import os

        key = "EARTHRUNTIME_API_KEY"
        previous = os.environ.get(key)
        os.environ.pop(key, None)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / ".env"
                path.write_text('# comment\nEARTHRUNTIME_API_KEY="test-key-not-real"\n', encoding="utf-8")
                load_dotenv(path)
                self.assertEqual(os.environ[key], "test-key-not-real")
                path.write_text("EARTHRUNTIME_API_KEY=other-value\n", encoding="utf-8")
                load_dotenv(path)
                self.assertEqual(os.environ[key], "test-key-not-real")
        finally:
            if previous is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous


if __name__ == "__main__":
    unittest.main()
