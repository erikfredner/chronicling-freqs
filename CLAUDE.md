# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

`chronicling-freqs` is a Python 3.14 project managed with `uv`. It downloads pre-batched OCR archives from the Library of Congress Chronicling America collection, counts word frequencies by year, and produces per-year word frequency CSVs.

## Commands

```bash
uv sync                                                 # install dependencies
uv run main.py                                          # run with defaults
uv run main.py --limit 5                               # test with the 5 smallest archives
uv run main.py --workers 8                             # set multiprocessing workers
uv run main.py --output-dir my_output/                 # custom output dir
uv run main.py --max-year 1920                         # skip files after this year (default: 1930)
uv run plot.py "the,verily,train"                      # saves to plots/the_verily_train.png
uv run plot.py "the,verily" --no-rolling-avg           # linear regression + 95% CI instead
uv run plot.py "the,verily" --db /data/counts.db       # custom DB path
uv add <package>                                        # add a dependency
```

## Architecture

Three modules with a clear separation of concerns:

- **`downloader.py`** — `BatchInfo` dataclass; `RateLimiter` enforces a sliding-window limit (10 requests per 600 s); `fetch_catalog(session)` fetches the 2,766-item dataset listing from the LC; `download_batch(info, dest_dir, session)` streams a `.tar.bz2` archive to disk with SHA-256 verification and exponential back-off retries (5s, 10s, 20s, 40s). 429 responses consume the full window before retrying.
- **`processor.py`** — `tokenize(text)` extracts lowercase `[a-z]+` tokens; `count_archive_by_year(archive_path, workers)` extracts the archive to a temp dir, then uses `multiprocessing.Pool` to count words across all `ocr.txt` files in parallel, returning `{year: Counter}`.
- **`main.py`** — CLI orchestrator. Downloads and processes archives one at a time; a background thread downloads the next archive while the main thread processes the current one (`Queue(maxsize=1)` provides back-pressure). Accumulates word counts into SQLite (`output/counts.db`).
- **`plot.py`** — reads `counts.db` and plots relative word frequency trends. Maintains a `year_totals` cache table in the same DB (invalidated automatically when `completed_batches` row count changes, detected via `year_totals_meta`). Default mode draws a 5-year centered rolling average; `--no-rolling-avg` switches to linear regression with a 95% confidence interval. Saves PNG to `plots/` and opens it with `open`.

## Dataset Notes

- Catalog URL: `https://www.loc.gov/collections/chronicling-america/datasets/?fo=json&at=datasets`
- 2,766 archives totaling ~2.34 TB; sizes range from ~59 KB to ~3.79 GB per `.tar.bz2`
- Archive internal structure: `lccn/year/month/day/ed-N/seq-N/ocr.txt` (lccn is the first path component; year is the second)
- Download URLs: `https://chroniclingamerica.loc.gov/data/ocr/{batch_name}.tar.bz2`

## Output

`output/counts.db` — SQLite database accumulating word counts across all batches. Tables: `word_counts (year, word, count)`, `completed_batches (batch, size, ts)`, `year_totals (year, total)`, and `year_totals_meta (key, value)` (the last two are managed by `plot.py` as a frequency cache).
