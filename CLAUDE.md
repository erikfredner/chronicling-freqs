# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

`chronicling-freqs` is a Python 3.14 project managed with `uv`. It downloads pre-batched OCR archives from the Library of Congress Chronicling America collection, counts word frequencies by year, and produces per-year word frequency CSVs.

## Commands

```bash
uv run main.py                                          # run with defaults
uv run main.py --workers 8                             # set multiprocessing workers
uv run main.py --output-dir my_output/                 # custom output dir
uv run main.py --download-delay 10                     # increase delay between downloads
uv add <package>                                        # add a dependency
```

## Architecture

Three modules with a clear separation of concerns:

- **`downloader.py`** — `BatchInfo` dataclass; `fetch_catalog(session)` fetches the 2,766-item dataset listing from the LC; `download_batch(info, dest_dir, session)` streams a `.tar.bz2` archive to disk with SHA-256 verification, exponential back-off retries, and a polite delay between requests.
- **`processor.py`** — `tokenize(text)` extracts lowercase `[a-z]+` tokens; `count_archive_by_year(archive_path, workers)` extracts the archive to a temp dir, then uses `multiprocessing.Pool` to count words across all `ocr.txt` files in parallel, returning `{year: Counter}`.
- **`main.py`** — CLI orchestrator. Downloads and processes archives one at a time; a background thread downloads the next archive while the main thread processes the current one (`Queue(maxsize=1)` provides back-pressure). Accumulates word counts into SQLite (`output/counts.db`). After all archives are processed, writes per-year CSVs and sets `output/progress.json` to `{"finalized": true}`.

## Dataset Notes

- Catalog URL: `https://www.loc.gov/collections/chronicling-america/datasets/?fo=json&at=datasets`
- 2,766 archives totaling ~2.34 TB; sizes range from ~59 KB to ~3.79 GB per `.tar.bz2`
- Archive internal structure: `year/month/day/ed-N/seq-N/ocr.txt` (year is the first path component)
- Download URLs: `https://chroniclingamerica.loc.gov/data/ocr/{batch_name}.tar.bz2`

## Output

`output/counts.db` — SQLite database accumulating word counts across all batches. Tables: `word_counts (year, word, count)` and `completed_batches (batch, size, ts)`.  
`output/YYYY.csv` — columns: `word`, `count`, `frequency` (fraction of all words that year), sorted descending by count. Written during finalization.  
`output/progress.json` — set to `{"finalized": true}` after CSV export completes.
