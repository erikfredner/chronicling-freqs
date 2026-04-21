"""Plot relative word frequency trends from counts.db."""

import argparse
import sqlite3
import subprocess
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
from scipy import stats
from tqdm import tqdm


def rolling_mean(y: np.ndarray, window: int = 5) -> np.ndarray:
    """Centered rolling mean; edges handled with min_periods=1."""
    result = np.empty_like(y, dtype=float)
    half = window // 2
    for i in range(len(y)):
        lo = max(0, i - half)
        hi = min(len(y), i + half + 1)
        result[i] = y[lo:hi].mean()
    return result


def open_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    # Large page cache and memory-mapped I/O to speed up sequential reads.
    conn.execute("PRAGMA cache_size=-2097152")   # 2 GB
    conn.execute("PRAGMA mmap_size=137438953472") # 128 GB
    return conn


def ensure_year_totals(conn: sqlite3.Connection) -> None:
    """Persist a year_totals cache in the DB.

    Building it requires a single GROUP BY scan of word_counts (the same cost
    as the old per-run totals query), but the result is stored permanently so
    every subsequent call to plot.py is near-instant.

    Staleness is detected by comparing completed_batches COUNT(*) — an O(1)
    primary-key index scan — to the count stored when the cache was last
    written.  The cache is only rebuilt when new batches have been added, not
    for any other reason.
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS year_totals (
            year  INTEGER PRIMARY KEY,
            total INTEGER NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS year_totals_meta (
            key   TEXT    PRIMARY KEY,
            value INTEGER NOT NULL
        )
    """)
    conn.commit()

    # O(1): completed_batches uses its TEXT primary key as a covering index.
    try:
        current = conn.execute(
            "SELECT COUNT(*) FROM completed_batches"
        ).fetchone()[0]
    except sqlite3.OperationalError:
        # completed_batches doesn't exist yet (plot.py run before main.py).
        current = 0

    row = conn.execute(
        "SELECT value FROM year_totals_meta WHERE key = 'batch_count'"
    ).fetchone()
    cached_at = row[0] if row else None

    if cached_at is not None and cached_at == current:
        return

    if cached_at is None:
        print(
            "Building year_totals cache (may take several minutes)...",
            file=sys.stderr,
        )
    else:
        print(
            f"Rebuilding year_totals cache "
            f"(completed batches: {cached_at} → {current})...",
            file=sys.stderr,
        )

    conn.execute("DELETE FROM year_totals")
    conn.execute("""
        INSERT INTO year_totals (year, total)
        SELECT year, SUM(count) FROM word_counts GROUP BY year
    """)
    conn.execute(
        "INSERT OR REPLACE INTO year_totals_meta (key, value)"
        " VALUES ('batch_count', ?)",
        (current,),
    )
    conn.commit()
    print("Cache built.", file=sys.stderr)


def get_word_freqs(
    conn: sqlite3.Connection,
    words: list[str],
    totals: dict[int, int],
) -> dict[str, dict[int, float]]:
    """Return {word: {year: relative_frequency}} using indexed point lookups.

    Queries use the leading key of the PRIMARY KEY (year, word), so each
    lookup is O(log n) rather than a full-table scan.
    """
    result: dict[str, dict[int, float]] = {w: {} for w in words}
    for year in tqdm(sorted(totals), desc="Years", unit="yr"):
        total = totals[year]
        if total == 0:
            continue
        for word in words:
            row = conn.execute(
                "SELECT count FROM word_counts WHERE year = ? AND word = ?",
                (year, word),
            ).fetchone()
            if row:
                result[word][year] = row[0] / total
    return result


def plot_word_trends(words: list[str], db_path: Path, output: Path | None, rolling_avg: bool = True) -> None:
    conn = open_db(db_path)
    ensure_year_totals(conn)
    totals: dict[int, int] = dict(
        conn.execute("SELECT year, total FROM year_totals").fetchall()
    )

    freqs = get_word_freqs(conn, [w.lower() for w in words], totals)
    conn.close()

    fig, ax = plt.subplots(figsize=(13, 6))
    colors = plt.cm.tab10.colors

    for i, word in enumerate(words):
        color = colors[i % len(colors)]
        word_data = freqs[word.lower()]
        if not word_data:
            print(f"Warning: '{word}' not found in database", file=sys.stderr)
            continue

        x = np.array(sorted(word_data), dtype=float)
        y = np.array([word_data[yr] for yr in x.astype(int)])

        ax.scatter(x, y, color=color, alpha=0.5, s=18, zorder=3, label=word)

        if len(x) < 3:
            continue

        if rolling_avg:
            ax.plot(x, rolling_mean(y), color=color, linewidth=2)
        else:
            slope, intercept, _r, _p, stderr = stats.linregress(x, y)
            fit_y = slope * x + intercept

            n = len(x)
            t_val = stats.t.ppf(0.975, df=n - 2)
            x_mean = x.mean()
            S_xx = np.sum((x - x_mean) ** 2)
            se_fit = stderr * np.sqrt(S_xx / n + (x - x_mean) ** 2)
            ci = t_val * se_fit

            ax.plot(x, fit_y, color=color, linewidth=2)
            ax.fill_between(x, fit_y - ci, fit_y + ci, color=color, alpha=0.15)

    ax.set_xlabel("Year")
    ax.set_ylabel("Relative Frequency")
    suffix = "  [5-year rolling average]" if rolling_avg else ""
    ax.set_title(f"Word Frequency Trends — Chronicling America Newspapers{suffix}")
    ax.legend(bbox_to_anchor=(1.02, 1), loc="upper left", borderaxespad=0)
    fig.tight_layout()

    fig.savefig(output, dpi=150)
    print(f"Saved to {output}", file=sys.stderr)
    subprocess.run(["open", output])


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Plot relative word frequency trends from counts.db."
    )
    parser.add_argument(
        "words",
        help="Comma-separated words to plot (e.g. the,verily,train)",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=Path("output/counts.db"),
        help="Path to counts.db (default: output/counts.db)",
    )
    parser.add_argument(
        "--no-rolling-avg",
        dest="rolling_avg",
        action="store_false",
        default=True,
        help="Disable 5-year rolling average and show linear regression instead",
    )
    args = parser.parse_args()

    words = [w.strip() for w in args.words.split(",")]
    plots_dir = Path("plots")
    plots_dir.mkdir(exist_ok=True)
    output = plots_dir / ("_".join(words) + ".png")
    plot_word_trends(words, args.db, output, args.rolling_avg)


if __name__ == "__main__":
    main()
