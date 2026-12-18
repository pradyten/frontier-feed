"""Polite HTTP: one client for every adapter.

- A minimum interval per host (arXiv asks for pauses; Semantic Scholar allows ~1 request/s with a key).
- Retries with backoff on 429 / 5xx and network errors, honouring Retry-After (seconds or an
  HTTP date). The policy can differ per host (`RetryPolicy`): arXiv's OAI-PMH endpoint gets more
  retries and a longer backoff (config `arxiv_oai.retry`, #78).
- A caller may pass `give_up_at` (a time.monotonic() value): no retry sleeps past it, so a run's
  time budget holds even through a storm of 503s.
- An optional disk cache (data/cache, gitignored) so a second run doesn't re-fetch.
- Secrets (API keys) are never part of a cache key, a log line or an error message; error
  messages and retry log lines name the host (and path) only, never params. A key sent in a
  header (`x-api-key`, Authorization) is never forwarded on a redirect to another host or to http.
- Per-host counters, so the run log can report calls and (for OpenAlex) usage per day
  (`ingest.openalex.usage_counts` reads `calls` and `headers_seen`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import httpx

log = logging.getLogger(__name__)
# httpx logs every request's full URL at INFO, params included (a resumptionToken, OpenAlex's
# api_key). Nothing here turns INFO on today, but if anything does, those lines must not appear.
logging.getLogger("httpx").setLevel(logging.WARNING)

USER_AGENT = "frontier-feed/0.1 (personal research tool; +https://github.com/pradyten/frontier-feed)"
SECRET_PARAMS = {"api_key", "apikey", "key", "mailto"}
SECRET_HEADERS = {"x-api-key", "authorization"}


RETRY_STATUS = (429, 500, 502, 503, 504)


class HttpError(RuntimeError):
    """Final failure of a request. `status` is the last HTTP status (None for a network error),
    `host` the host name: both are safe to log (no path, params or keys)."""

    def __init__(self, msg: str, status: int | None = None, host: str = "", kind: str = "",
                 budget_spent: bool = False):
        super().__init__(msg)
        self.status, self.host, self.kind = status, host, kind
        self.budget_spent = budget_spent     # retries stopped by the caller's give_up_at, not exhausted


def describe(e: BaseException) -> str:
    """An error as it may appear in logs, alerts and the night file: the class name, plus the HTTP
    status (or network error class) and host for an HttpError, e.g. `HttpError:503@oaipmh.arxiv.org`.
    Never the message (it could quote content) and never a URL's path or params."""
    name = type(e).__name__
    if isinstance(e, HttpError):
        what = str(e.status) if e.status else (e.kind or "network")
        return f"{name}:{what}@{e.host}" if e.host else f"{name}:{what}"
    return name


@dataclass(frozen=True)
class RetryPolicy:
    """Retries after the first try; the wait starts at backoff_s and doubles up to backoff_max_s.
    A Retry-After header raises the wait (never lowers it), capped at retry_after_max_s."""
    max_retries: int = 5
    backoff_s: float = 2.0
    backoff_max_s: float = 120.0
    retry_after_max_s: float = 600.0

    @classmethod
    def from_cfg(cls, d: dict | None) -> "RetryPolicy":
        d = d or {}
        return cls(**{k: d[k] for k in ("max_retries", "backoff_s", "backoff_max_s", "retry_after_max_s") if k in d})


def retry_after_seconds(value: str | None, now: datetime | None = None) -> float | None:
    """Retry-After as seconds: delta-seconds or an HTTP date (RFC 9110 section 10.2.3)."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - (now or datetime.now(timezone.utc))).total_seconds())


def where(url: str) -> str:
    """Host and path only: what an error message may name. Never params: a resumptionToken or a
    query could end up in an alert or a log (#78 review)."""
    u = urlsplit(url)
    return f"{u.netloc}{u.path}"


def redact(url: str, params: dict | None = None) -> str:
    """The URL as it may appear in logs and cache keys: secret params dropped."""
    safe = {k: v for k, v in (params or {}).items() if k.lower() not in SECRET_PARAMS}
    return url + ("?" + urlencode(sorted(safe.items()), doseq=True) if safe else "")


def _same_host(a: httpx.URL, b: httpx.URL) -> bool:
    """True when a secret header may go on from a to b: same host and port, and no step down
    from https to http."""
    return (a.host.lower() == b.host.lower() and a.port == b.port
            and not (a.scheme == "https" and b.scheme != "https"))


class Http:
    def __init__(self, cache_dir: Path | None = None, min_interval: dict[str, float] | None = None,
                 timeout: float = 60.0, max_retries: int = 5, offline: bool = False,
                 policies: dict[str, RetryPolicy] | None = None, transport=None, sleep=None, clock=None):
        self.cache_dir = cache_dir
        self.clock = clock or time.monotonic         # the clock `give_up_at` is measured on
        self.min_interval = min_interval or {}
        self.max_retries = max_retries
        self.default_policy = RetryPolicy(max_retries=max_retries)
        self.policies = policies or {}               # per host
        self._sleep = sleep or time.sleep            # tests pass a fake
        self.offline = offline          # cache only; raises on a miss (for re-running the report)
        self._last: dict[str, float] = {}
        self.calls: Counter[str] = Counter()        # network calls per host
        self.cache_hits: Counter[str] = Counter()
        self.headers_seen: dict[str, dict] = {}     # last response headers per host (usage meters)
        self._client = httpx.Client(timeout=timeout, follow_redirects=True,
                                    headers={"User-Agent": USER_AGENT}, transport=transport)

    # ---- cache -------------------------------------------------------------------------------
    def _cache_path(self, method: str, url: str, params: dict | None, body) -> Path | None:
        if not self.cache_dir:
            return None
        ident = method + " " + redact(url, params) + " " + (json.dumps(body, sort_keys=True) if body else "")
        h = hashlib.sha256(ident.encode()).hexdigest()[:32]
        return self.cache_dir / urlsplit(url).netloc / f"{h}.json"

    # ---- request -----------------------------------------------------------------------------
    def request(self, method: str, url: str, *, params: dict | None = None, json_body=None,
                headers: dict | None = None, cache: bool = True, expect_json: bool = False,
                give_up_at: float | None = None, expect_bytes: bool = False, max_bytes: int | None = None,
                refuse=None):
        """Returns text (parsed JSON when expect_json, raw bytes when expect_bytes: never cached).
        expect_bytes streams the body and stops past `max_bytes` (or past `give_up_at`), raising
        HttpError kind "too_large" (or "timeout"), never retried. Raises HttpError on final failure.
        `refuse(url) -> bool`: URLs never loaded. Checked on the URL and on every redirect before
        it's followed, so a link that redirects to a refused host is never loaded (HttpError with
        kind `refused`)."""
        if refuse and refuse(url):
            raise HttpError(f"refused: {where(url)}", host=urlsplit(url).netloc, kind="refused")
        cpath = self._cache_path(method, url, params, json_body) if cache and not expect_bytes else None
        if cpath and cpath.exists():
            self.cache_hits[urlsplit(url).netloc] += 1
            payload = json.loads(cpath.read_text(encoding="utf-8"))
            return payload["body"]
        if self.offline:
            raise HttpError(f"offline cache miss: {where(url)}", host=urlsplit(url).netloc, kind="offline")
        host = urlsplit(url).netloc
        pol = self.policies.get(host, self.default_policy)
        delay = pol.backoff_s
        status, kind, budget_spent = None, "", False
        for attempt in range(pol.max_retries + 1):
            self._wait(host)
            try:
                r = self._send(method, url, params, json_body, headers, refuse, stream=expect_bytes)
            except httpx.TooManyRedirects:
                # a redirect loop doesn't heal on a retry: fail now
                self.calls[host] += 1
                raise HttpError(f"TooManyRedirects: {where(url)}", host=host, kind="TooManyRedirects") from None
            except httpx.HTTPError as e:
                status, kind = None, type(e).__name__
                r = None
            self.calls[host] += 1
            wait = delay
            if r is not None:
                self.headers_seen[host] = {k.lower(): v for k, v in r.headers.items()
                                           if k.lower() not in SECRET_HEADERS}
                if r.status_code < 400:
                    if expect_bytes:
                        return self._read_capped(r, host, url, max_bytes, give_up_at, self.clock)
                    body = r.json() if expect_json else r.text
                    if cpath:
                        cpath.parent.mkdir(parents=True, exist_ok=True)
                        cpath.write_text(json.dumps({"url": redact(url, params), "body": body}),
                                         encoding="utf-8")
                    return body
                status, kind = r.status_code, ""
                if expect_bytes:
                    r.close()
                if r.status_code not in RETRY_STATUS:
                    break
                ra = retry_after_seconds(r.headers.get("retry-after"))
                if ra is not None:
                    wait = max(wait, min(ra, pol.retry_after_max_s))
            if attempt >= pol.max_retries:
                break
            if give_up_at is not None and self.clock() + wait > give_up_at:
                log.info("giving up on %s after %s: the run's time budget is spent", host, status or kind)
                budget_spent = True
                break
            log.info("retry %s after %s (%.0fs)", host, status or kind, wait)
            self._sleep(wait)
            delay = min(max(delay * 2, wait), pol.backoff_max_s)
        err = f"HTTP {status}" if status else kind
        raise HttpError(f"{err}: {where(url)}", status=status, host=host, kind=kind, budget_spent=budget_spent)

    MAX_REDIRECTS = 10

    def _send(self, method, url, params, json_body, headers, refuse, stream=False):
        req = self._client.build_request(method, url, params=params, json=json_body, headers=headers)
        keyed = any(k.lower() in SECRET_HEADERS for k in (headers or {}))
        if not refuse and not keyed:
            return self._client.send(req, stream=stream)
        # Follow redirects by hand: check each target before it's requested (refuse), and keep a
        # key header on the host it was meant for. httpx's own redirect handling strips only
        # Authorization off-origin; an `x-api-key` (Semantic Scholar) would follow a redirect to
        # any host (#83 re-review). So a secret header is dropped from any hop whose host differs
        # from the original request's, or that leaves https.
        r = self._client.send(req, stream=stream, follow_redirects=False)
        hops = 0
        while r.is_redirect and r.next_request is not None:
            nreq = r.next_request
            r.close()
            if hops >= self.MAX_REDIRECTS:
                raise httpx.TooManyRedirects("too many redirects", request=nreq)
            nxt = str(nreq.url)
            if refuse and refuse(nxt):
                raise HttpError(f"refused redirect: {where(nxt)}", host=urlsplit(nxt).netloc, kind="refused")
            if keyed and not _same_host(req.url, nreq.url):
                for k in [k for k in nreq.headers if k.lower() in SECRET_HEADERS]:
                    del nreq.headers[k]
                log.info("redirect off %s: key header dropped", req.url.host)
            r = self._client.send(nreq, stream=stream, follow_redirects=False)
            hops += 1
        return r

    @staticmethod
    def _read_capped(r, host: str, url: str, max_bytes: int | None, give_up_at: float | None,
                     clock=time.monotonic) -> bytes:
        try:
            declared = r.headers.get("content-length")
            if max_bytes and declared and declared.isdigit() and int(declared) > max_bytes:
                raise HttpError(f"too large: {where(url)}", host=host, kind="too_large")
            out = bytearray()
            for chunk in r.iter_bytes():
                out += chunk
                if max_bytes and len(out) > max_bytes:
                    raise HttpError(f"too large: {where(url)}", host=host, kind="too_large")
                if give_up_at is not None and clock() > give_up_at:
                    raise HttpError(f"timeout: {where(url)}", host=host, kind="timeout")
            return bytes(out)
        except httpx.HTTPError as e:
            raise HttpError(f"{type(e).__name__}: {where(url)}", host=host, kind=type(e).__name__) from None
        finally:
            r.close()

    def get(self, url: str, **kw):
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw):
        return self.request("POST", url, **kw)

    def _wait(self, host: str):
        gap = self.min_interval.get(host, 0.0)
        if gap:
            wait = self._last.get(host, 0.0) + gap - time.monotonic()
            if wait > 0:
                self._sleep(wait)
        self._last[host] = time.monotonic()
