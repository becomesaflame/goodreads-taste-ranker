import unittest

from goodreads_taste_ranker.rank import annotate_already_read, rank_books
from goodreads_taste_ranker.records import Book


def _book(**kwargs) -> Book:
    defaults = dict(title="Title", author="Ada", book_id="1", review_id="9")
    defaults.update(kwargs)
    return Book(**defaults)


class RankTests(unittest.TestCase):
    def test_orders_by_score_and_skips_already_read(self):
        books = [
            _book(title="Low", book_id="1", score=0.2, enjoyment_score=1),
            _book(title="High", book_id="2", score=0.9, enjoyment_score=4),
            _book(title="Zero", book_id="3", score=0.0, enjoyment_score=0),
            _book(title="Reread", book_id="4", score=0.99, also_on_read_shelf=True, user_rating=5),
            _book(title="Missing", book_id="5", score=None),
        ]
        ranked = rank_books(books, include_read=False)
        self.assertEqual([book.title for book in ranked if book.rank], ["High", "Low", "Zero"])
        self.assertEqual([book.rank for book in ranked if book.title == "High"], [1])
        reread = next(book for book in ranked if book.title == "Reread")
        self.assertIsNone(reread.rank)
        self.assertFalse(reread.included_in_ranking)
        missing = next(book for book in ranked if book.title == "Missing")
        self.assertIsNone(missing.rank)
        self.assertTrue(missing.included_in_ranking)

    def test_include_read_ranks_them(self):
        books = [
            _book(title="New", book_id="1", score=0.4),
            _book(title="Old", book_id="2", score=0.8, also_on_read_shelf=True),
        ]
        ranked = rank_books(books, include_read=True)
        self.assertEqual([book.title for book in ranked], ["Old", "New"])
        self.assertEqual([book.rank for book in ranked], [1, 2])

    def test_tie_breaks_on_enjoyment_then_title(self):
        books = [
            _book(title="B", book_id="1", score=0.5, enjoyment_score=1),
            _book(title="A", book_id="2", score=0.5, enjoyment_score=3),
        ]
        ranked = rank_books(books, include_read=False)
        self.assertEqual([book.title for book in ranked], ["A", "B"])

    def test_already_read_matches_book_id_not_a_different_edition(self):
        to_read = [
            _book(title="Shared", book_id="10", author="Ada"),
            _book(title="Shared", book_id="11", author="Ada"),
            _book(title="No Cover", book_id=None, review_id="8", author="Ada"),
        ]
        read = [
            _book(title="Shared", book_id="10", author="Ada", rating=4),
            _book(title="No Cover", book_id=None, review_id="7", author="Ada", rating=2),
        ]
        matched = annotate_already_read(to_read, read)
        self.assertEqual(matched, 2)
        self.assertTrue(to_read[0].also_on_read_shelf)
        self.assertEqual(to_read[0].user_rating, 4)
        self.assertFalse(to_read[1].also_on_read_shelf)
        self.assertTrue(to_read[2].also_on_read_shelf)
        self.assertEqual(to_read[2].user_rating, 2)


if __name__ == "__main__":
    unittest.main()
