"""Catalog fetching and archive downloading for Chronicling America bulk OCR datasets."""

import hashlib
import time
from dataclasses import dataclass
from pathlib import Path

import requests

CATALOG_URL = (
    "https://www.loc.gov/collections/chronicling-america/datasets/?fo=json&at=datasets"
)
DOWNLOAD_DELAY = 5.0  # polite seconds between downloads
USER_AGENT = "chronicling-freqs/0.2 (academic word frequency research)"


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
    delay: float = DOWNLOAD_DELAY,
) -> Path:
    """Stream-download a batch archive to dest_dir, verify SHA-256, return path.

    Sleeps `delay` seconds before starting, then retries with exponential
    back-off on transient errors. Raises on 4xx or checksum mismatch.
    """
    dest_path = dest_dir / f"{info.batch}.tar.bz2"
    _retryable = (
        requests.Timeout,
        requests.ConnectionError,
        requests.exceptions.ChunkedEncodingError,
    )

    time.sleep(delay)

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
            if e.response is not None and e.response.status_code < 500:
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
