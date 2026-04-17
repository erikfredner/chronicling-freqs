"""Chronicling America word frequency pipeline using bulk OCR dataset archives.

Downloads pre-batched .tar.bz2 archives from the LC, counts words per year
using multiprocessing, accumulates into SQLite, and writes one CSV per year.

Output CSV columns: word, count, frequency
  frequency = count / total_words_that_year

Progress is tracked in output/counts.db (completed batches + word counts).
Set output/progress.json to {"finalized": true} after CSV export completes.
"""

import csv
import json
import queue
import sqlite3
import sys
import threading
import time
from collections import Counter
from pathlib import Path
import argparse

import requests
from tqdm import tqdm

from downloader import DOWNLOAD_DELAY, BatchInfo, download_batch, fetch_catalog
from processor import count_archive_by_year

_DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS word_counts (
    year  INTEGER NOT NULL,
    word  TEXT    NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (year, word)
);
CREATE TABLE IF NOT EXISTS completed_batches (
    batch TEXT PRIMARY KEY,
    size  INTEGER NOT NULL,
    ts    REAL    NOT NULL
);
"""


def open_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.executescript(_DB_SCHEMA)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def is_batch_done(conn: sqlite3.Connection, batch: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM completed_batches WHERE batch = ?", (batch,)
    ).fetchone() is not None


def mark_batch_done(conn: sqlite3.Connection, batch: str, size: int) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO completed_batches (batch, size, ts) VALUES (?, ?, ?)",
        (batch, size, time.time()),
    )
    conn.commit()


def flush_counts_to_db(conn: sqlite3.Connection, year_counts: dict[int, Counter]) -> None:
    """Upsert all word counts into the DB in a single transaction."""
    rows = [
        (year, word, count)
        for year, counter in year_counts.items()
        for word, count in counter.items()
    ]
    with conn:
        conn.executemany(
            "INSERT INTO word_counts (year, word, count) VALUES (?, ?, ?)"
            " ON CONFLICT(year, word) DO UPDATE SET count = count + excluded.count",
            rows,
        )


def finalize_csvs(conn: sqlite3.Connection, output_dir: Path) -> None:
    """Write one output/YYYY.csv per year from accumulated DB counts."""
    years = [
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT year FROM word_counts ORDER BY year"
        )
    ]
    for year in tqdm(years, desc="Writing CSVs", unit="year"):
        rows = conn.execute(
            "SELECT word, count FROM word_counts WHERE year = ? ORDER BY count DESC",
            (year,),
        ).fetchall()
        total = sum(c for _, c in rows)
        if total == 0:
            continue
        with (output_dir / f"{year}.csv").open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["word", "count", "frequency"])
            for word, count in rows:
                writer.writerow([word, count, f"{count / total:.6f}"])


def load_progress(progress_path: Path) -> dict:
    if progress_path.exists():
        return json.loads(progress_path.read_text())
    return {}


def save_progress(progress_path: Path, progress: dict) -> None:
    progress_path.write_text(json.dumps(progress, indent=2))


def run_pipeline(
    pending: list[BatchInfo],
    conn: sqlite3.Connection,
    archive_dir: Path,
    session: requests.Session,
    workers: int | None,
    delay: float,
    max_year: int | None,
) -> None:
    """Download and process archives concurrently.

    A background thread downloads the next archive while the main thread
    processes the current one. Queue(maxsize=1) provides back-pressure so
    at most one archive is waiting at any time (≤2 archives on disk).
    """
    if not pending:
        return

    q: queue.Queue[tuple[BatchInfo | None, Path | None]] = queue.Queue(maxsize=1)

    def _downloader() -> None:
        for info in pending:
            try:
                path = download_batch(info, archive_dir, session, delay=delay)
                q.put((info, path))
            except Exception as e:
                print(f"\nDownload failed for {info.batch}: {e}", file=sys.stderr)
                q.put((info, None))
        q.put((None, None))  # sentinel

    t = threading.Thread(target=_downloader, daemon=True)
    t.start()

    with tqdm(total=len(pending), desc="Batches", unit="batch") as pbar:
        while True:
            info, archive_path = q.get()
            if info is None:
                break
            pbar.set_description(f"{info.batch}")
            if archive_path is None:
                pbar.update(1)
                continue
            try:
                year_counts = count_archive_by_year(archive_path, workers, max_year)
                flush_counts_to_db(conn, year_counts)
                mark_batch_done(conn, info.batch, archive_path.stat().st_size)
                archive_path.unlink()
            except Exception as e:
                print(f"\nProcessing failed for {info.batch}: {e}", file=sys.stderr)
                archive_path.unlink(missing_ok=True)
            pbar.update(1)

    t.join()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Aggregate Chronicling America word frequencies from bulk OCR archives."
    )
    parser.add_argument("--output-dir", type=Path, default=Path("output"),
                        help="Directory for CSVs, counts.db, and progress.json (default: output/)")
    parser.add_argument("--archive-dir", type=Path, default=None,
                        help="Temp directory for downloaded archives (default: output-dir/archives/)")
    parser.add_argument("--workers", type=int, default=None,
                        help="Multiprocessing workers for word counting (default: cpu count)")
    parser.add_argument("--download-delay", type=float, default=DOWNLOAD_DELAY,
                        help=f"Seconds to wait between archive downloads (default: {DOWNLOAD_DELAY})")
    parser.add_argument("--limit", type=int, default=None,
                        help="Process only the N smallest remaining archives (useful for testing)")
    parser.add_argument("--max-year", type=int, default=1930,
                        help="Skip OCR files from years after this year (default: 1930)")
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    archive_dir = args.archive_dir or (args.output_dir / "archives")
    archive_dir.mkdir(parents=True, exist_ok=True)

    progress_path = args.output_dir / "progress.json"
    progress = load_progress(progress_path)

    if progress.get("finalized"):
        print(
            "Already finalized. Delete output/progress.json to re-run.",
            file=sys.stderr,
        )
        return

    db_path = args.output_dir / "counts.db"
    conn = open_db(db_path)

    session = requests.Session()
    session.headers["User-Agent"] = "chronicling-freqs/0.2 (academic word frequency research)"

    try:
        print("Fetching catalog...", file=sys.stderr)
        catalog = fetch_catalog(session)
        pending = sorted(
            (b for b in catalog if not is_batch_done(conn, b.batch)),
            key=lambda b: b.size,
        )
        if args.limit is not None:
            pending = pending[: args.limit]
        print(
            f"{len(pending)}/{len(catalog)} batches remaining.", file=sys.stderr
        )

        run_pipeline(
            pending,
            conn,
            archive_dir,
            session,
            workers=args.workers,
            delay=args.download_delay,
            max_year=args.max_year,
        )

        still_pending = [b for b in catalog if not is_batch_done(conn, b.batch)]
    except KeyboardInterrupt:
        print("\nInterrupted — progress saved in counts.db.", file=sys.stderr)
        conn.close()
        sys.exit(0)

    conn.close()

    if still_pending:
        print(
            f"{len(still_pending)}/{len(catalog)} batches still remaining. Re-run to continue.",
            file=sys.stderr,
        )
        return

    conn = open_db(db_path)
    try:
        finalize_csvs(conn, args.output_dir)
    finally:
        conn.close()

    save_progress(progress_path, {"finalized": True})
    print(f"Done. CSVs written to {args.output_dir}", file=sys.stderr)


if __name__ == "__main__":
    main()
