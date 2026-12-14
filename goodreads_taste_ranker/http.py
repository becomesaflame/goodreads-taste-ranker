"""HTTP helpers. The API key is never put in an error string."""

from __future__ import annotations

import gzip
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = (
    "goodreads-taste-ranker/0.1 "
    "(personal shelf ranking; +https://github.com/becomesaflame/goodreads-taste-ranker)"
)
MAX_BYTES = 6_000_000

_SECRET_RE = re.compile(r"(?i)(bearer\s+)[^\s\"']+")
_ENV_RE = re.compile(r"(?i)(EARTHRUNTIME_API_KEY\s*=\s*)\S+")


class HttpError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class AuthError(HttpError):
    """The model endpoint rejected the API key. Do not retry."""


class HttpResponse:
    def __init__(self, status: int, body: str, url: str):
        self.status = status
        self.body = body
        self.url = url


def redact(text: str, secret: str | None = None) -> str:
    cleaned = text or ""
    if secret:
        cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = _SECRET_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _ENV_RE.sub(r"\1[REDACTED]", cleaned)
    return cleaned


def error_message(status: int, body: str, secret: str | None = None) -> str:
    detail = ""
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        payload = None
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            detail = str(err.get("message") or err.get("code") or "")
        elif isinstance(err, str):
            detail = err
    if not detail:
        detail = re.sub(r"\s+", " ", body or "").strip()[:180]
    text = f"HTTP {status}" + (f": {detail}" if detail else "")
    return redact(text, secret)


class _Limiter:
    def __init__(self, interval: float):
        self.interval = max(0.0, interval)
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        if self.interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            if now < self._next:
                time.sleep(self._next - now)
            self._next = time.monotonic() + self.interval


class HttpClient:
    def __init__(
        self,
        *,
        timeout: float = 45,
        retries: int = 4,
        goodreads_delay: float = 0.5,
        user_agent: str = USER_AGENT,
    ):
        self.timeout = timeout
        self.retries = max(1, retries)
        self.user_agent = user_agent
        self.google_books_disabled = False
        self._goodreads = _Limiter(goodreads_delay)
        self._openlibrary = _Limiter(0.25 if goodreads_delay else 0.0)
        self._google = _Limiter(0.35 if goodreads_delay else 0.0)

    def get(self, url: str) -> HttpResponse:
        return self._send("GET", url, data=None, headers=None, secret=None)

    def post_json(self, url: str, payload: dict, api_key: str) -> HttpResponse:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        return self._send("POST", url, data=data, headers=headers, secret=api_key)

    def _pace(self, url: str) -> None:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if host.endswith("goodreads.com"):
            self._goodreads.wait()
        elif host.endswith("openlibrary.org"):
            self._openlibrary.wait()
        elif host.endswith("googleapis.com"):
            self._google.wait()

    def _send(
        self,
        method: str,
        url: str,
        *,
        data: bytes | None,
        headers: dict | None,
        secret: str | None,
    ) -> HttpResponse:
        last_error: Exception | None = None
        for attempt in range(1, self.retries + 1):
            self._pace(url)
            req_headers = {"User-Agent": self.user_agent, "Accept-Encoding": "gzip"}
            if headers:
                req_headers.update(headers)
            request = urllib.request.Request(url, data=data, headers=req_headers, method=method)
            retry_after = None
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    raw = response.read(MAX_BYTES + 1)
                    if len(raw) > MAX_BYTES:
                        raise HttpError("response too large", status=getattr(response, "status", None))
                    body = _decode(raw, response.headers)
                    status = getattr(response, "status", 200)
                    return HttpResponse(status=status, body=body, url=response.geturl())
            except HttpError as exc:
                last_error = exc
                if exc.status is not None and exc.status not in (429, 500, 502, 503, 504):
                    raise
            except urllib.error.HTTPError as exc:
                body_bytes = exc.read(4000)
                body = body_bytes.decode("utf-8", "replace")
                message = error_message(exc.code, body, secret)
                if exc.code in (401, 403):
                    raise AuthError(message) from None
                last_error = HttpError(message, status=exc.code)
                if exc.code == 429 and "googleapis.com" in url:
                    self.google_books_disabled = True
                if exc.code not in (429, 500, 502, 503, 504):
                    raise last_error from None
                if exc.headers is not None:
                    retry_after = exc.headers.get("Retry-After")
            except urllib.error.URLError as exc:
                last_error = HttpError(redact(f"request failed: {exc.reason}", secret))
            if attempt >= self.retries:
                break
            time.sleep(_retry_delay(attempt, retry_after))
        if last_error:
            raise last_error
        raise HttpError("request failed")


def _decode(raw: bytes, headers) -> str:
    encoding = (headers.get("Content-Encoding") or "").lower()
    if raw[:2] == b"\x1f\x8b" or encoding == "gzip":
        try:
            raw = gzip.decompress(raw)
        except OSError:
            pass
    charset = "utf-8"
    match = re.search(r"charset=([\w.-]+)", headers.get("Content-Type") or "", re.I)
    if match:
        charset = match.group(1)
    return raw.decode(charset, errors="replace")


def _retry_delay(attempt: int, retry_after: str | None) -> float:
    if retry_after:
        try:
            return min(60.0, max(0.5, float(retry_after)))
        except ValueError:
            pass
    return min(30.0, 1.5 * (2 ** (attempt - 1)))
