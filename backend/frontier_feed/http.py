"""Polite HTTP: one client for every adapter.

- A minimum interval per host (arXiv asks for pauses; Semantic Scholar allows ~1 request/s with a key).
- Retries with backoff on 429 / 5xx, honouring Retry-After.
- An optional disk cache (data/cache, gitignored) so a second run doesn't re-fetch.
- Secrets (API keys) are never part of a cache key, a log line or an error message.
- Per-host counters, so the run log can report calls and (for OpenAlex) usage per day.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import httpx

log = logging.getLogger(__name__)

USER_AGENT = "frontier-feed/0.1 (personal research tool; +https://github.com/pradyten/frontier-feed)"
SECRET_PARAMS = {"api_key", "apikey", "key", "mailto"}
SECRET_HEADERS = {"x-api-key", "authorization"}


class HttpError(RuntimeError):
    pass


def redact(url: str, params: dict | None = None) -> str:
    """The URL as it may appear in logs and cache keys: secret params dropped."""
    safe = {k: v for k, v in (params or {}).items() if k.lower() not in SECRET_PARAMS}
    return url + ("?" + urlencode(sorted(safe.items()), doseq=True) if safe else "")


class Http:
    def __init__(self, cache_dir: Path | None = None, min_interval: dict[str, float] | None = None,
                 timeout: float = 60.0, max_retries: int = 5, offline: bool = False):
        self.cache_dir = cache_dir
        self.min_interval = min_interval or {}
        self.max_retries = max_retries
        self.offline = offline          # cache only; raises on a miss (for re-running the report)
        self._last: dict[str, float] = {}
        self.calls: Counter[str] = Counter()        # network calls per host
        self.cache_hits: Counter[str] = Counter()
        self.headers_seen: dict[str, dict] = {}     # last response headers per host (usage meters)
        self._client = httpx.Client(timeout=timeout, follow_redirects=True,
                                    headers={"User-Agent": USER_AGENT})

    # ---- cache -------------------------------------------------------------------------------
    def _cache_path(self, method: str, url: str, params: dict | None, body) -> Path | None:
        if not self.cache_dir:
            return None
        ident = method + " " + redact(url, params) + " " + (json.dumps(body, sort_keys=True) if body else "")
        h = hashlib.sha256(ident.encode()).hexdigest()[:32]
        return self.cache_dir / urlsplit(url).netloc / f"{h}.json"

    # ---- request -----------------------------------------------------------------------------
    def request(self, method: str, url: str, *, params: dict | None = None, json_body=None,
                headers: dict | None = None, cache: bool = True, expect_json: bool = False):
        """Returns text (or parsed JSON when expect_json). Raises HttpError on final failure."""
        cpath = self._cache_path(method, url, params, json_body) if cache else None
        if cpath and cpath.exists():
            self.cache_hits[urlsplit(url).netloc] += 1
            payload = json.loads(cpath.read_text(encoding="utf-8"))
            return payload["body"]
        if self.offline:
            raise HttpError(f"offline cache miss: {redact(url, params)}")
        host = urlsplit(url).netloc
        delay = 2.0
        for attempt in range(self.max_retries + 1):
            self._wait(host)
            try:
                r = self._client.request(method, url, params=params, json=json_body, headers=headers)
            except httpx.HTTPError as e:
                err = f"{type(e).__name__}"
                r = None
            self.calls[host] += 1
            if r is not None:
                self.headers_seen[host] = {k.lower(): v for k, v in r.headers.items()
                                           if k.lower() not in SECRET_HEADERS}
                if r.status_code < 400:
                    body = r.json() if expect_json else r.text
                    if cpath:
                        cpath.parent.mkdir(parents=True, exist_ok=True)
                        cpath.write_text(json.dumps({"url": redact(url, params), "body": body}),
                                         encoding="utf-8")
                    return body
                err = f"HTTP {r.status_code}"
                if r.status_code not in (429, 500, 502, 503, 504):
                    break
                ra = r.headers.get("retry-after")
                if ra and ra.isdigit():
                    delay = max(delay, float(ra))
            if attempt < self.max_retries:
                log.info("retry %s after %s (%.0fs)", redact(url, params), err, delay)
                time.sleep(delay)
                delay = min(delay * 2, 120)
        raise HttpError(f"{err}: {redact(url, params)}")

    def get(self, url: str, **kw):
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw):
        return self.request("POST", url, **kw)

    def _wait(self, host: str):
        gap = self.min_interval.get(host, 0.0)
        if gap:
            wait = self._last.get(host, 0.0) + gap - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        self._last[host] = time.monotonic()
