# goodreads-taste-ranker

Rank every book on a Goodreads user's to-read shelf by how likely that reader is to like it, using their own star ratings and the [clef-flash](https://huggingface.co/Cloudflare/clef-flash) decision model.

The tool reads a public Goodreads user id and two shelf names. It writes a ranked list. It does not know which books a library has, which ones are already downloaded, or anything about availability. Join the output to another list on `goodreads_book_id`.

## Setup

Python 3.9 or newer. No third-party packages.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

Or, without installing, from this directory:

```bash
python -m goodreads_taste_ranker --help
```

Set the model key in the environment. A gitignored `.env` file is loaded if it is present, and it does not override variables that are already set.

```bash
cp .env.example .env
# edit .env so EARTHRUNTIME_API_KEY is your earthruntime bearer token
```

The key is read from `EARTHRUNTIME_API_KEY`. It is not printed in logs or error messages. Do not commit `.env`.

## Usage

Your Goodreads user id is the number in your profile URL, `https://www.goodreads.com/user/show/<id>-name`. Open your profile while signed in and copy that number. It is not your username.

```bash
goodreads-taste-ranker \
  --user-id <your-user-id> \
  --to-read-shelf to-read \
  --read-shelf read \
  --out results/
```

Useful flags:

| Flag | Default | What it does |
| --- | --- | --- |
| `--model` | `clef-flash` | Model name sent in the request |
| `--base-url` | `https://api.earthruntime.com/v1` | Origin of the API. `/systemone` is appended unless the URL already ends with it |
| `--include-read` | off | Also score books that are already on the read shelf |
| `--dry-run` | off | Fetch shelves and write an unscored list. Does not call the model |
| `--no-descriptions` | off | Skip description lookups |
| `--limit N` | all | Score at most N to-read books (alphabetical). The rest are listed unscored |
| `--concurrency` | 4 | Parallel score requests |
| `--delay` | 0.5 | Seconds between Goodreads requests |
| `--refresh-shelves` | off | Ignore the cached shelf |
| `--cache-dir` | `.cache/goodreads-taste-ranker` | Shelves, descriptions, and scores |
| `--max-profile-tokens` | 10000 | Approximate budget for the ratings text |
| `--prompt-version` | `1` | Part of the score cache key |

`--dry-run` is the way to check shelf coverage without a key. If the key is missing and this flag is not set, the command fetches and caches the shelves, then exits before calling the model.

## Output

Three files in `--out`:

- `ranked.json` — metadata plus a `books` array
- `ranked.csv` — one row per to-read book, same columns every run
- `ranked.md` — a Markdown table of the ranking, then a short table of books left out because they are already read

Stable fields for joins:

| Field | Meaning |
| --- | --- |
| `goodreads_book_id` | Goodreads book id. Empty when the widget had no cover and autocomplete did not match that exact title |
| `goodreads_review_id` | Shelf review id. Present even when the book id is missing |
| `title`, `author` | As shown on the shelf |
| `score` | Probability, from 0 to 1, that the reader would rate the book 4 or 5 stars. This is the ranking key |
| `enjoyment_score` | Expected level on a 0–4 rubric (dislike, about 3 stars, mixed, about 4 stars, love) |
| `enjoyment_label` | The rubric label nearest that level |
| `also_on_read_shelf` | The same book id is on the read shelf (or, if there is no book id, the same title and author) |
| `included_in_ranking` | False for already-read books unless `--include-read` |
| `rank` | 1-based rank among included books that have a score. Empty when excluded or unscored |
| `user_rating` | The reader's existing rating, when this book is also on the read shelf |
| `description`, `description_source` | Short blurb and where it came from (`goodreads`, `openlibrary`, `googlebooks`) |
| `score_status` | `scored`, `cached`, `dry-run`, `skipped-already-read`, `not-scored`, or `error` |

`ranked.json` also records whether each shelf fetch looks short, the profile token estimate, and the rubric. Already-read books stay in the file so a later join still sees the whole to-read shelf. They are unranked unless you pass `--include-read`.

## How a score is requested

Each to-read book is one HTTP request. The body is the System One decision shape:

```json
{
  "model": "clef-flash",
  "state": "<the reader's ratings, one book per line>",
  "questions": {
    "like": {
      "type": "noul",
      "instructions": "Based on the reader's ratings in the state, the reader will like this book and would rate it 4 or 5 stars: \"Title\" by Author. Description: ..."
    },
    "enjoy": {
      "type": "score",
      "instructions": "Based on the reader's ratings in the state, how much will the reader enjoy this book: \"Title\" by Author. Description: ...",
      "criteria": [
        "will dislike it (1-2 stars)",
        "probably will not like it (about 3 stars)",
        "mixed or unsure",
        "probably will like it (about 4 stars)",
        "will love it (5 stars)"
      ]
    }
  }
}
```

`POST` goes to `{base-url}/systemone` with `Authorization: Bearer $EARTHRUNTIME_API_KEY`. The default host is `https://api.earthruntime.com/v1/systemone`. A `noul` answer is the probability of the statement (`answers.like.noul`). A `score` answer is the expected rubric value (`answers.enjoy.score`), which can be fractional.

The same ratings text is the `state` for every book. Several books in one request are not used. In a working prototype, putting more than one book in the question list changed the probabilities (one book was 0.794 alone and 0.612 in a batch), so those numbers would not be comparable. Two questions about the *same* book (`like` and `enjoy`) stay in one request, which matches that prototype.

Requests are cached on disk by book id (or review id), profile hash, model name, and prompt version. A rerun only calls the model for books that are new or whose ratings profile changed. Raise `--prompt-version` if you change the wording and want fresh scores.

The profile is the rated books on the read shelf: star rating, title, and author. Unrated books are skipped. The lines are sorted so the same shelf always produces the same text. clef-flash's input limit is 16384 tokens. A few hundred ratings fit (a couple of thousand tokens). If a profile would exceed `--max-profile-tokens` (default 10000, leaving room for the question and for a rough 4-characters-per-token estimate), the lowest-signal rows are dropped first — ratings closest to 3 stars — and a one-line count of what was omitted is appended. 1-star and 5-star rows are kept over 3-star rows.

Descriptions are attached to the question, not the profile. The Goodreads book page is tried first (same book id). Open Library, then Google Books, are fallbacks. A missing description is sent as `(none available)`.

## How the shelf is fetched

Signed-out shelf pages redirect to sign-in. The RSS feed returns 404. The old XML list API returns 401 without a Goodreads developer key, and Goodreads no longer issues those keys. This tool does not log in.

The public custom widget still works:

`https://www.goodreads.com/review/custom_widget/<user id>?shelf=<shelf>&num_books=100&sort=...&order=...&widget_id=...`

Limits that showed up in practice:

- Each response contains at most 100 books. `num_books=200` still returns 100. A `page` parameter does not move the window.
- For a stable sort such as `date_added`, a new `widget_id` repeats the same 100 books.
- `sort=random` with a new `widget_id` returns a different sample of 100.

The fetch requests those stable windows first (newest and oldest, both ends of title and author, average rating, publication date, and a few others). On a public shelf of about 300 books, those windows were enough to reach the count shown on the profile. If they are not, it draws `sort=random` samples until the unique count reaches the profile count (`/user/show/<id>` lists `to-read (N)` and `read (N)`), or until several random samples in a row add nothing, or until `--max-widget-requests` (default 60 per shelf). Two extra random samples run after the count is met, in case the profile number is slightly behind. Books are deduped by Goodreads book id, then by review id. Requests use a descriptive User-Agent, a short delay, and retries on 429 and 5xx.

If the unique count is still below the profile count, the log, `ranked.md`, and `fetch.*.incomplete` in the JSON all say the shelf looks incomplete. Treat that ranking as missing books. `--refresh-shelves` tries again. Shelf counts are whatever Goodreads prints on the profile; if the profile page cannot be read, the tool says the expected count is unknown and stops on the random-sample stall instead.

A book with no cover has no book id in the widget. The tool keeps the review id and asks Goodreads autocomplete for a hit whose main title matches. A near miss (a dramatized adaptation, a different series entry, an unpublished placeholder) is left with a null book id rather than a wrong one.

## Tests

No network:

```bash
python -m unittest discover -s tests -t .
```

## Limitations

- Scores are the model's probability for this prompt and this profile, not a calibrated prediction of a future Goodreads rating. Compare them only across single-book requests that share a profile hash, model, and prompt version.
- The widget sample can miss books. The incomplete flag is the check. A private shelf, or a Goodreads change that stops serving the widget, will not be fetched.
- Profile order is by rating and title, not by the date the book was read. The widget HTML does not include dates. Truncation therefore drops middling ratings rather than the oldest ones.
- Description pages are large, and some books have none. Cached descriptions are reused.
- Google Books may answer 429. That source is skipped for the rest of the run; Goodreads and Open Library are still tried.
- The model call needs `EARTHRUNTIME_API_KEY` and spends credits. There is no live call in the test suite.
