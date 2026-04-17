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
```

All options:

| Flag | Default | Description |
|------|---------|-------------|
| `--output-dir` | `output/` | Directory for CSVs, `counts.db`, and `progress.json` |
| `--archive-dir` | `output/archives/` | Temp directory for downloaded `.tar.bz2` files |
| `--workers` | CPU count | Multiprocessing workers for word counting |
| `--download-delay` | `5.0` | Seconds to wait between archive downloads |
| `--limit N` | — | Process only the N smallest remaining archives |

## Resumability

Progress is tracked in `output/counts.db`. If the run is interrupted, restart with the same command and it picks up where it left off — completed batches are skipped. Once all archives are processed, per-year CSVs are written and `output/progress.json` is set to `{"finalized": true}`. Delete that file to re-export CSVs without reprocessing archives.

## Architecture

```
downloader.py   fetch catalog → download .tar.bz2 archives with SHA-256 verification
processor.py    extract archive → count words per year via multiprocessing Pool
main.py         orchestrate pipeline; background download thread + foreground processing
                accumulate counts into SQLite; write CSVs at the end
```

A background thread downloads the next archive while the main thread processes the current one. A `Queue(maxsize=1)` keeps at most two archives on disk at any time.

Word counts accumulate across all batches in `output/counts.db` via SQL upserts:

```sql
INSERT INTO word_counts (year, word, count) VALUES (?, ?, ?)
ON CONFLICT(year, word) DO UPDATE SET count = count + excluded.count;
```

Frequencies are computed from the final totals after all batches are done, not incrementally.

## Data source

LC Chronicling America bulk datasets: <https://www.loc.gov/collections/chronicling-america/datasets/>

2,766 `.tar.bz2` archives, ranging from ~59 KB to ~3.8 GB each (~2.3 TB total). Each archive contains OCR text files at paths of the form `{lccn}/{year}/{month}/{day}/ed-{n}/seq-{n}/ocr.txt`.
