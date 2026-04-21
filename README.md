# chronicling-freqs

Builds per-year word frequency datasets from the Library of Congress [Chronicling America](https://chroniclingamerica.loc.gov/) newspaper collection. The LC publishes pre-batched OCR archives covering roughly 22 million newspaper pages from 1770–1963; this project downloads those archives, counts words by year using multiprocessing, and writes one CSV per year.

## Output

`output/YYYY.csv` — one row per word, sorted descending by count:

```
word,count,frequency
the,4812943,0.063241
and,2901887,0.038142
...
```

`frequency` is each word's share of all tokens that year.

`plots/WORDS.png` — relative frequency trend chart produced by `plot.py`.

## Requirements

- Python 3.14+
- [uv](https://docs.astral.sh/uv/)

## Usage

```bash
# Install dependencies
uv sync

# Full run — downloads all ~2,766 archives (~2.3 TB total, runs for days)
uv run main.py

# Test with the 5 smallest archives first
uv run main.py --limit 5

# Tune worker count and output location
uv run main.py --workers 8 --output-dir /data/output

# Only count words up to 1920 (skip later OCR files)
uv run main.py --max-year 1920

# Plot word frequency trends (saves to plots/the_verily_train.png)
uv run plot.py "the,verily,train"

# Plot without rolling average (shows linear regression + confidence interval instead)
uv run plot.py "the,verily,train" --no-rolling-avg
```

All `main.py` options:

| Flag | Default | Description |
|------|---------|-------------|
| `--output-dir` | `output/` | Directory for CSVs, `counts.db`, and `progress.json` |
| `--archive-dir` | `<output-dir>/archives/` | Temp directory for downloaded `.tar.bz2` files |
| `--workers` | CPU count | Multiprocessing workers for word counting |
| `--limit N` | — | Process only the N smallest remaining archives |
| `--max-year` | `1930` | Skip OCR files from years after this value |

All `plot.py` options:

| Flag | Default | Description |
|------|---------|-------------|
| `--db` | `output/counts.db` | Path to counts.db |
| `--no-rolling-avg` | — | Show linear regression + 95% CI instead of 5-year rolling average |

## Resumability

Progress is tracked in `output/counts.db`. If the run is interrupted, restart with the same command and it picks up where it left off — completed batches are skipped. Once all archives are processed, per-year CSVs are written and `output/progress.json` is set to `{"finalized": true}`. Delete that file to re-export CSVs without reprocessing archives.

## Architecture

```
downloader.py   fetch catalog → download .tar.bz2 archives with SHA-256 verification
processor.py    extract archive → count words per year via multiprocessing Pool
main.py         orchestrate pipeline; background download thread + foreground processing
                accumulate counts into SQLite; write CSVs at the end
plot.py         read counts.db → plot relative word frequency trends over time
```

A background thread downloads the next archive while the main thread processes the current one. A `Queue(maxsize=1)` keeps at most two archives on disk at any time.

Downloads are rate-limited to 10 requests per 600-second sliding window (`RateLimiter` in `downloader.py`). 429 responses wait out the full window before retrying; other transient errors use exponential back-off (5s, 10s, 20s, 40s).

Word counts accumulate across all batches in `output/counts.db` via SQL upserts:

```sql
INSERT INTO word_counts (year, word, count) VALUES (?, ?, ?)
ON CONFLICT(year, word) DO UPDATE SET count = count + excluded.count;
```

Frequencies are computed from the final totals after all batches are done, not incrementally.

`plot.py` maintains a `year_totals` cache in the same DB to avoid rescanning `word_counts` on every plot. The cache is invalidated automatically when new batches are added (detected via a `completed_batches` row count stored in `year_totals_meta`).

## Data source

LC Chronicling America bulk datasets: <https://www.loc.gov/collections/chronicling-america/datasets/>

2,766 `.tar.bz2` archives, ranging from ~59 KB to ~3.8 GB each (~2.3 TB total). Each archive contains OCR text files at paths of the form `{lccn}/{year}/{month}/{day}/ed-{n}/seq-{n}/ocr.txt`.
