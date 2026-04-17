"""Catalog fetching and archive downloading for Chronicling America bulk OCR datasets."""

import hashlib
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import requests

CATALOG_URL = (
    "https://www.loc.gov/collections/chronicling-america/datasets/?fo=json&at=datasets"
)
RATE_LIMIT_REQUESTS = 10   # max requests per window
RATE_LIMIT_WINDOW = 600.0  # window size in seconds (10 minutes)
USER_AGENT = "chronicling-freqs/0.2 (academic word frequency research)"


class RateLimiter:
    """Sliding-window rate limiter: at most max_requests per window seconds."""

    def __init__(self, max_requests: int, window: float) -> None:
        self._max = max_requests
        self._window = window
        self._times: list[float] = []

    def acquire(self) -> None:
        """Block until a request slot is available, then claim it."""
        now = time.monotonic()
        cutoff = now - self._window
        self._times = [t for t in self._times if t > cutoff]
        if len(self._times) >= self._max:
            sleep_for = self._window - (now - self._times[0])
            if sleep_for > 0:
                time.sleep(sleep_for)
        self._times.append(time.monotonic())

    def wait_time(self) -> float:
        """Seconds until the oldest in-window request exits the window, or 0 if a slot is free."""
        now = time.monotonic()
        active = [t for t in self._times if t > now - self._window]
        if len(active) < self._max:
            return 0.0
        return self._window - (now - active[0])


@dataclass
class BatchInfo:
    batch: str
    url: str
    size: int
    sha256: str | None


def fetch_catalog(session: requests.Session) -> list[BatchInfo]:
    """Fetch the dataset catalog and return all BatchInfo entries."""
    resp = session.get(CATALOG_URL, timeout=60)
    resp.raise_for_status()
    data = resp.json()
    return [
        BatchInfo(
            batch=d["batch"],
            url=d["url"],
            size=d["size"],
            sha256=d.get("sha256"),
        )
        for d in data.get("datasets", [])
    ]


def download_batch(
    info: BatchInfo,
    dest_dir: Path,
    session: requests.Session,
    *,
    retries: int = 5,
    limiter: RateLimiter | None = None,
) -> Path:
    """Stream-download a batch archive to dest_dir, verify SHA-256, return path.

    Calls limiter.acquire() before the first attempt to enforce the sliding-
    window rate limit, then retries with exponential back-off on transient
    errors. Raises on 4xx or checksum mismatch.
    """
    dest_path = dest_dir / f"{info.batch}.tar.bz2"
    _retryable = (
        requests.Timeout,
        requests.ConnectionError,
        requests.exceptions.ChunkedEncodingError,
    )

    if limiter is not None:
        limiter.acquire()

    for attempt in range(retries):
        try:
            hasher = hashlib.sha256()
            with session.get(info.url, stream=True, timeout=600) as resp:
                resp.raise_for_status()
                with dest_path.open("wb") as f:
                    for chunk in resp.iter_content(chunk_size=131_072):  # 128 KiB
                        f.write(chunk)
                        hasher.update(chunk)

            if info.sha256 is not None:
                digest = hasher.hexdigest()
                if digest != info.sha256:
                    dest_path.unlink(missing_ok=True)
                    raise ValueError(
                        f"SHA-256 mismatch for {info.batch}: "
                        f"expected {info.sha256}, got {digest}"
                    )

            return dest_path

        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 429:
                if "Retry-After" in e.response.headers:
                    wait = float(e.response.headers["Retry-After"])
                elif limiter is not None:
                    wait = limiter.wait_time()
                else:
                    wait = RATE_LIMIT_WINDOW
                print(
                    f"\n429 rate-limited on {info.batch}; "
                    f"waiting {wait:.0f}s before retry",
                    file=sys.stderr,
                )
                for remaining in range(int(wait), 0, -1):
                    print(f"\r  retrying in {remaining}s...  ", end="", flush=True, file=sys.stderr)
                    time.sleep(1)
                print(file=sys.stderr)
            elif e.response is not None and e.response.status_code < 500:
                raise
        except _retryable:
            pass

        if attempt == retries - 1:
            dest_path.unlink(missing_ok=True)
            raise RuntimeError(
                f"Failed to download {info.batch} after {retries} attempts"
            )

        time.sleep(2 ** attempt * 5)  # 5, 10, 20, 40 s

    raise RuntimeError("unreachable")
