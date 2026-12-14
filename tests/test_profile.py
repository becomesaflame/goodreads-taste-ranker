import unittest

from goodreads_taste_ranker.profile import build_profile, estimate_tokens
from goodreads_taste_ranker.records import Book


def _rated(book_id, title, rating):
    return Book(title=title, author="Ada", book_id=book_id, rating=rating)


class ProfileTests(unittest.TestCase):
    def test_estimate_tokens_is_about_four_characters(self):
        self.assertEqual(estimate_tokens("a" * 40), 10)
        self.assertEqual(estimate_tokens(""), 0)

    def test_skips_unrated_and_dedupes(self):
        books = [
            _rated("1", "Loved", 5),
            Book(title="Unread", author="Ada", book_id="2", rating=None),
            _rated("1", "Loved", 4),
        ]
        profile = build_profile(books, max_tokens=10000)
        self.assertEqual(profile.rated_count, 1)
        self.assertIn("5 | Loved | Ada", profile.text)
        self.assertNotIn("Unread", profile.text)
        self.assertFalse(profile.truncated)

    def test_hash_ignores_input_order(self):
        books = [_rated("1", "Loved", 5), _rated("2", "Fine", 3)]
        forward = build_profile(books)
        backward = build_profile(list(reversed(books)))
        self.assertEqual(forward.profile_hash, backward.profile_hash)
        self.assertEqual(forward.text, backward.text)

    def test_truncation_keeps_extreme_ratings(self):
        pad = " story" * 12
        books = [
            _rated("1", "Loved" + pad, 5),
            _rated("2", "Hated" + pad, 1),
            _rated("3", "Mid" + pad, 3),
            _rated("4", "Liked" + pad, 4),
            _rated("5", "Disliked" + pad, 2),
        ]
        found = None
        for cap in range(40, 2000):
            profile = build_profile(books, max_tokens=cap)
            if set(profile.used_ids) == {"b:1", "b:2"} and "Omitted lower-signal ratings" in profile.text:
                found = profile
                break
        self.assertIsNotNone(found)
        self.assertTrue(found.truncated)
        self.assertGreater(found.omitted_count, 0)
        self.assertIn("5 | Loved", found.text)
        self.assertIn("1 | Hated", found.text)
        self.assertNotIn("Mid" + pad, found.text)
        self.assertIn("Omitted lower-signal ratings", found.text)

    def test_empty_profile(self):
        profile = build_profile([Book(title="Unread", book_id="1")])
        self.assertIn("no star ratings", profile.text)
        self.assertEqual(profile.rated_count, 0)


if __name__ == "__main__":
    unittest.main()
