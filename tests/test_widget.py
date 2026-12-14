import unittest

from goodreads_taste_ranker.records import Book, BookIndex
from goodreads_taste_ranker.widget import (
    fill_missing_book_ids,
    harvest_shelf,
    parse_shelf_counts,
    parse_widget,
    pick_book_id,
    widget_url,
)


def _stars(*, active=0, half=0, inactive=0) -> str:
    def img(name: str) -> str:
        return f'<img alt="" src="https://s.gr-assets.com/images/layout/{name}.png" />'

    parts = [img("gr_flat_red_star_active") for _ in range(active)]
    parts += [img("gr_flat_red_star_50pct") for _ in range(half)]
    parts += [img("gr_flat_red_star_inactive") for _ in range(inactive)]
    return "".join(parts)


def _block(title, author, review_id, book_id, star_html) -> str:
    if book_id:
        cover = (
            "https://i.gr-assets.com/images/S/compressed.photo.goodreads.com/"
            f"books/10l/{book_id}._SX50_.jpg"
        )
    else:
        cover = "https://s.gr-assets.com/assets/nophoto/book/50x75.png"
    return f"""
    <div class="gr_custom_each_container_1">
      <a title="{title}" rel="nofollow" href="https://www.goodreads.com/review/show/{review_id}?utm=1">
        <img src="{cover}" />
      </a>
      <div class="gr_custom_rating_1"><span class=" staticStars">{star_html}</span></div>
      <div class="gr_custom_author_1">by <a href="https://www.goodreads.com/author/show/7.Ann">{author}</a></div>
    </div>
    """


def _page(blocks, shelf="read") -> str:
    header = (
        f'<a href="https://www.goodreads.com/review/list/42?shelf={shelf}&amp;utm_medium=api">books</a>'
    )
    return header + "".join(blocks)


class ParseWidgetTests(unittest.TestCase):
    def test_ratings_book_id_and_entities(self):
        html = _page(
            [
                _block("A &amp; B", "Ann Example", "11", "101", _stars(active=5)),
                _block("Half Star", "Ann Example", "12", "102", _stars(active=3, half=1, inactive=1)),
                _block("Unread", "Ann Example", "13", None, _stars(inactive=5)),
            ]
        )
        shelf, books = parse_widget(html)
        self.assertEqual(shelf, "read")
        self.assertEqual([book.title for book in books], ["A & B", "Half Star", "Unread"])
        self.assertEqual(books[0].rating, 5)
        self.assertEqual(books[0].book_id, "101")
        self.assertEqual(books[0].review_id, "11")
        self.assertEqual(books[0].author, "Ann Example")
        self.assertEqual(books[0].author_id, "7")
        self.assertEqual(books[1].rating, 3.5)
        self.assertIsNone(books[2].rating)
        self.assertIsNone(books[2].book_id)
        self.assertEqual(books[2].review_id, "13")

    def test_javascript_widget_unescapes_apostrophe(self):
        html = _block("Tom's Book", "Ann Example", "5", "55", _stars(active=4))
        escaped = (
            html.replace("\\", "\\\\")
            .replace("'", "\\'")
            .replace('"', '\\"')
            .replace("</", "<\\/")
            .replace("\n", "\\n")
        )
        raw = "var widget_code = '" + escaped + "';\n"
        shelf, books = parse_widget(raw)
        self.assertEqual(len(books), 1)
        self.assertEqual(books[0].title, "Tom's Book")
        self.assertEqual(books[0].rating, 4)
        self.assertEqual(books[0].book_id, "55")

    def test_inactive_stars_are_not_five(self):
        html = _page([_block("Plain", "Ann", "1", "9", _stars(inactive=5))])
        _, books = parse_widget(html)
        self.assertIsNone(books[0].rating)

    def test_merge_keeps_first_rating_on_conflict(self):
        index = BookIndex()
        index.add(Book(title="Same", book_id="1", review_id="9", rating=5, author="A"))
        index.add(Book(title="Same", book_id="1", review_id="9", rating=4, author="A"))
        self.assertEqual(len(index.books), 1)
        self.assertEqual(index.books[0].rating, 5)
        self.assertTrue(index.books[0].rating_conflict)

    def test_shelf_counts(self):
        html = """
        <a class="actionLinkLite userShowPageShelfListItem" href="/review/list/42?shelf=to-read">
          to-read&lrm; (1,026)
        </a>
        <a class="actionLinkLite userShowPageShelfListItem" href="/review/list/42?shelf=read">
          read&lrm; (338)
        </a>
        """
        self.assertEqual(parse_shelf_counts(html), {"to-read": 1026, "read": 338})

    def test_widget_url_asks_for_one_hundred(self):
        url = widget_url("42", "to-read", "date_added", "d", "99")
        self.assertIn("/review/custom_widget/42?", url)
        self.assertIn("num_books=100", url)
        self.assertIn("shelf=to-read", url)
        self.assertIn("sort=date_added", url)


class HarvestTests(unittest.TestCase):
    def test_stops_when_the_shelf_count_is_reached(self):
        pages = {
            ("date_added", "d"): [_book("1", "A"), _book("2", "B")],
            ("title", "a"): [_book("2", "B"), _book("3", "C")],
            ("author", "a"): [_book("4", "D")],
        }
        calls = []

        def fetch(sort, order, _index):
            calls.append((sort, order))
            return "to-read", pages.get((sort, order), [])

        result = harvest_shelf(
            fetch,
            shelf="to-read",
            expected_count=3,
            max_requests=10,
            stall_limit=2,
            sorts=[("date_added", "d"), ("title", "a"), ("author", "a")],
            confirm_rounds=0,
        )
        self.assertEqual(result.fetched_count, 3)
        self.assertFalse(result.incomplete)
        self.assertEqual(calls, [("date_added", "d"), ("title", "a")])

    def test_random_sampling_stops_after_a_stall(self):
        def fetch(sort, order, _index):
            if sort == "title":
                return "read", [_book("1", "A"), _book("2", "B")]
            return "read", [_book("1", "A")]

        result = harvest_shelf(
            fetch,
            shelf="read",
            expected_count=5,
            max_requests=10,
            stall_limit=2,
            sorts=[("title", "a")],
            confirm_rounds=0,
        )
        self.assertTrue(result.incomplete)
        self.assertEqual(result.fetched_count, 2)
        self.assertEqual(result.requests, 3)

    def test_wrong_shelf_is_ignored(self):
        def fetch(sort, order, _index):
            return "read", [_book("1", "A")]

        result = harvest_shelf(
            fetch,
            shelf="to-read",
            expected_count=1,
            max_requests=5,
            stall_limit=1,
            sorts=[("title", "a")],
            confirm_rounds=0,
        )
        self.assertEqual(result.fetched_count, 0)
        self.assertTrue(result.incomplete)
        self.assertTrue(any("ignored" in warning for warning in result.warnings))


class BookIdMatchTests(unittest.TestCase):
    def test_autocomplete_requires_the_same_main_title(self):
        dramatized = {
            "bookId": "6646852",
            "title": "Elantris (3 of 3) [Dramatized Adaptation]",
            "author": {"name": "Brandon Sanderson"},
        }
        exact = {
            "bookId": "111",
            "title": "Elantris 3",
            "author": {"name": "Brandon Sanderson"},
        }
        self.assertIsNone(pick_book_id("Elantris 3 (Elantris, #3)", "Brandon Sanderson", [dramatized]))
        self.assertEqual(
            pick_book_id("Elantris 3 (Elantris, #3)", "Brandon Sanderson", [dramatized, exact]),
            "111",
        )
        self.assertIsNone(pick_book_id("Elantris 3", "Someone Else", [exact]))

    def test_fill_missing_does_not_reuse_a_book_id(self):
        books = [
            Book(title="Kept", book_id="111", author="Ann"),
            Book(title="Elantris 3", author="Brandon Sanderson", review_id="9"),
        ]
        hits = [{"bookId": "111", "title": "Elantris 3", "author": {"name": "Brandon Sanderson"}}]
        filled = fill_missing_book_ids(books, lambda _title: hits)
        self.assertEqual(filled, 0)
        self.assertIsNone(books[1].book_id)


def _book(book_id: str, title: str) -> Book:
    return Book(title=title, author="Ann", book_id=book_id, review_id=book_id)


if __name__ == "__main__":
    unittest.main()
