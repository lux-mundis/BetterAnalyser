"""Small HTTP helper with on-disk caching, retries and polite rate limiting."""
from __future__ import annotations

import hashlib
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

USER_AGENT = "BetterAnalyser/0.1 (data collector)"
CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"

_last_request = 0.0


def fetch(url: str, *, max_age: float | None = None, final_after: str | None = None,
          min_interval: float = 0.25, retries: int = 3) -> bytes:
    """Return the body of `url`, using a cached copy when it is fresh enough.

    max_age: seconds a cached file stays valid; None = cache forever (finished seasons).
    final_after: ISO date; a copy saved before it was taken mid-season, so it is re-downloaded.
    """
    global _last_request
    cache_file = CACHE_DIR / hashlib.sha1(url.encode()).hexdigest()
    if cache_file.exists():
        age = time.time() - cache_file.stat().st_mtime
        partial = final_after and cache_file.stat().st_mtime < datetime.fromisoformat(
            final_after).timestamp()
        if (max_age is None and not partial) or (max_age is not None and age < max_age):
            return cache_file.read_bytes()

    last_err: Exception | None = None
    for attempt in range(retries):
        wait = min_interval - (time.time() - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read()
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            cache_file.write_bytes(body)
            return body
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise
            last_err = e
        except (urllib.error.URLError, TimeoutError) as e:
            last_err = e
        time.sleep(2 ** attempt)
    raise RuntimeError(f"Failed to fetch {url}: {last_err}")
