"""Fetcher: the only way adapters download from the web.

Every successful download goes through rawstore.store(); every failure goes
through rawstore.record_failure(). Nothing is downloaded without a manifest line.

Politeness: a minimum gap between requests to the same host, a short retry
with backoff on transient errors (timeouts, 429, 5xx), and an honest generic
User-Agent.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from noetic import rawstore

USER_AGENT = "noetic-city-adapter/0.1 (research data collection)"
RETRY_STATUSES = {429, 500, 502, 503, 504}


class Fetcher:
    def __init__(
        self,
        *,
        source: str,
        city: str,
        min_interval: float = 2.0,
        max_attempts: int = 3,
        backoff: float = 5.0,
        timeout: float = 60.0,
        root: Path = rawstore.DEFAULT_ROOT,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.source = source
        self.city = city
        self.min_interval = min_interval
        self.max_attempts = max_attempts
        self.backoff = backoff
        self.root = root
        self.client = client or httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        )
        self._sleep = sleep
        self._clock = clock
        self._last_request: dict[str, float] = {}

    def _wait_for_host(self, url: str) -> None:
        host = urlsplit(url).netloc
        last = self._last_request.get(host)
        if last is not None:
            gap = self.min_interval - (self._clock() - last)
            if gap > 0:
                self._sleep(gap)
        self._last_request[host] = self._clock()

    def fetch(
        self, url: str, *, native_id: str | None = None, note: str | None = None,
        post_json: dict | None = None, post_form: dict | None = None,
        headers: dict | None = None,
    ) -> str | None:
        """Download url into the raw store. Returns sha256, or None on failure.
        post_json: send a JSON POST (e.g. ASP.NET page methods); body recorded in the note.
        post_form: send a form POST (e.g. ASP.NET postbacks). Only the field names are
        recorded: form bodies carry large page state."""
        if post_json is not None:
            note = f"POST {json.dumps(post_json, sort_keys=True)}" + (f" | {note}" if note else "")
        elif post_form is not None:
            note = f"POST form fields={sorted(post_form)}" + (f" | {note}" if note else "")
        status: int | None = None
        error = ""
        for attempt in range(1, self.max_attempts + 1):
            self._wait_for_host(url)
            try:
                if post_json is not None:
                    resp = self.client.post(url, json=post_json, headers=headers)
                elif post_form is not None:
                    resp = self.client.post(url, data=post_form, headers=headers)
                else:
                    resp = self.client.get(url, headers=headers)
            except httpx.HTTPError as e:
                status, error = None, f"{type(e).__name__}: {e}"
            else:
                status = resp.status_code
                if resp.is_success:
                    final = str(resp.url)
                    return rawstore.store(
                        resp.content,
                        origin=url,
                        source=self.source,
                        city=self.city,
                        native_id=native_id,
                        content_type=resp.headers.get("content-type"),
                        status=status,
                        final_url=final if final != url else None,
                        note=note,
                        root=self.root,
                    )
                error = f"HTTP {status}"
                if status not in RETRY_STATUSES:
                    break  # 404/403 etc.: retrying won't help
            if attempt < self.max_attempts:
                self._sleep(self.backoff * attempt)

        rawstore.record_failure(
            origin=url,
            source=self.source,
            city=self.city,
            native_id=native_id,
            status=status,
            error=f"{error} after {attempt} attempt(s)",
            root=self.root,
        )
        return None

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> Fetcher:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
