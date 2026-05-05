"""Summary statistics from counts.db."""

import argparse
import sqlite3
import subprocess
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
import numpy as np
from scipy import stats
from tqdm import tqdm

from plot import ensure_year_totals, open_db


# ── 1. Year totals ────────────────────────────────────────────────────────────

def print_year_totals_table(totals: dict[int, int]) -> None:
    print(f"\n{'Year':>6}  {'Total Words':>15}  {'YoY Change':>12}")
    print("─" * 40)
    prev: int | None = None
    for year in sorted(totals):
        total = totals[year]
        change = f"{(total - prev) / prev * 100:+.1f}%" if prev is not None else "—"
        print(f"{year:>6}  {total:>15,}  {change:>12}")
        prev = total


def plot_year_totals(totals: dict[int, int], output: Path) -> None:
    years = sorted(totals)
    counts = [totals[y] for y in years]

    fig, ax = plt.subplots(figsize=(13, 5))
    ax.bar(years, counts, color="steelblue", width=0.8)
    ax.set_xlabel("Year")
    ax.set_ylabel("Total Words")
    ax.set_title("Total Words per Year — Chronicling America Newspapers")
    ax.yaxis.set_major_formatter(
        mticker.FuncFormatter(lambda v, _: f"{v / 1e9:.1f}B" if v >= 1e9 else f"{v / 1e6:.0f}M")
    )
    fig.tight_layout()
    fig.savefig(output, dpi=150)
    print(f"Saved to {output}", file=sys.stderr)
    subprocess.run(["open", str(output)])


# ── 2. Per-year word-frequency distribution ───────────────────────────────────

def compute_per_year_quantiles(
    conn: sqlite3.Connection, years: list[int]
) -> list[dict]:
    """Stream counts per year (primary-key range scan) and compute quantiles.

    Warning: this reads the full word_counts table; allow several minutes on
    large databases.
    """
    rows = []
    for year in tqdm(years, desc="Years", unit="yr"):
        counts = np.fromiter(
            (r[0] for r in conn.execute(
                "SELECT count FROM word_counts WHERE year = ?", (year,)
            )),
            dtype=np.int64,
        )
        if counts.size == 0:
            continue
        rows.append({
            "year": year,
            "n_words": counts.size,
            "mean": float(counts.mean()),
            "std": float(counts.std()),
            "min": int(counts.min()),
            "p25": float(np.percentile(counts, 25)),
            "p50": float(np.percentile(counts, 50)),
            "p75": float(np.percentile(counts, 75)),
            "p90": float(np.percentile(counts, 90)),
            "p99": float(np.percentile(counts, 99)),
            "max": int(counts.max()),
        })
    return rows


def print_quantile_table(rows: list[dict]) -> None:
    cols = ["Year", "N Words", "Mean", "Std", "Min", "p25", "p50", "p75", "p90", "p99", "Max"]
    widths = [6, 10, 9, 9, 10, 9, 9, 9, 9, 9, 12]
    header = "  ".join(f"{c:>{w}}" for c, w in zip(cols, widths))
    print(f"\n{header}")
    print("─" * len(header))
    for r in rows:
        vals = [
            f"{r['year']:>{widths[0]}}",
            f"{r['n_words']:>{widths[1]},}",
            f"{r['mean']:>{widths[2]}.1f}",
            f"{r['std']:>{widths[3]}.1f}",
            f"{r['min']:>{widths[4]},}",
            f"{r['p25']:>{widths[5]}.1f}",
            f"{r['p50']:>{widths[6]}.1f}",
            f"{r['p75']:>{widths[7]}.1f}",
            f"{r['p90']:>{widths[8]}.1f}",
            f"{r['p99']:>{widths[9]}.1f}",
            f"{r['max']:>{widths[10]},}",
        ]
        print("  ".join(vals))


# ── 3. Outlier years in top-N word growth ─────────────────────────────────────

def _fetch_top_words(conn: sqlite3.Connection, top_n: int) -> list[str]:
    print(f"Fetching top {top_n} words globally (full-table scan)…", file=sys.stderr)
    return [
        r[0]
        for r in conn.execute(
            "SELECT word, SUM(count) AS c FROM word_counts"
            " GROUP BY word ORDER BY c DESC LIMIT ?",
            (top_n,),
        ).fetchall()
    ]


def _top_sum_per_year(
    conn: sqlite3.Connection, words: list[str], years: list[int]
) -> dict[int, int]:
    placeholders = ",".join("?" * len(words))
    result: dict[int, int] = {}
    for year in tqdm(years, desc="Summing top words by year", unit="yr"):
        row = conn.execute(
            f"SELECT SUM(count) FROM word_counts"
            f" WHERE year = ? AND word IN ({placeholders})",
            (year, *words),
        ).fetchone()
        result[year] = row[0] or 0
    return result


def analyze_outlier_years(
    conn: sqlite3.Connection,
    totals: dict[int, int],
    output: Path,
    top_n: int = 100,
    z_thresh: float = 2.0,
) -> None:
    """Log-linear regression on sum of top-N words; flag residual outliers."""
    top_words = _fetch_top_words(conn, top_n)
    years = sorted(totals)
    yearly_sum = _top_sum_per_year(conn, top_words, years)

    x = np.array(years, dtype=float)
    y = np.array([yearly_sum[yr] for yr in years], dtype=float)
    log_y = np.log(np.where(y > 0, y, 1))  # guard log(0)

    slope, intercept, r, _p, stderr = stats.linregress(x, log_y)
    fitted_log_y = slope * x + intercept
    residuals = log_y - fitted_log_y
    std_resid = residuals / residuals.std()

    # ── table ────────────────────────────────────────────────────────────────
    r2 = r ** 2
    print(f"\nTop-{top_n} Word Sum: Log-Linear Growth Model  (R² = {r2:.4f})")
    print(f"{'Year':>6}  {'Observed':>14}  {'Expected':>14}  {'Resid (σ)':>10}  {'':>5}")
    print("─" * 58)
    for i, year in enumerate(years):
        flag = "***" if abs(std_resid[i]) > z_thresh else ""
        print(
            f"{year:>6}  {yearly_sum[year]:>14,}  "
            f"{int(np.exp(fitted_log_y[i])):>14,}  "
            f"{std_resid[i]:>10.2f}  {flag:>5}"
        )

    # ── chart ────────────────────────────────────────────────────────────────
    outlier_mask = np.abs(std_resid) > z_thresh
    expected = np.exp(fitted_log_y)

    # confidence band: ±z_thresh σ on log scale, back-transformed
    sigma = residuals.std()
    upper = np.exp(fitted_log_y + z_thresh * sigma)
    lower = np.exp(fitted_log_y - z_thresh * sigma)

    fig, ax = plt.subplots(figsize=(13, 6))
    ax.fill_between(x, lower, upper, color="steelblue", alpha=0.12,
                    label=f"±{z_thresh}σ band")
    ax.plot(x, expected, color="steelblue", linewidth=2, label="Expected (log-linear)")
    ax.scatter(x[~outlier_mask], y[~outlier_mask], color="steelblue",
               s=40, zorder=3, label="Year (normal)")
    ax.scatter(x[outlier_mask], y[outlier_mask], color="crimson",
               s=70, zorder=4, marker="D", label=f"Outlier (|σ| > {z_thresh})")

    for i in np.where(outlier_mask)[0]:
        ax.annotate(
            str(years[i]),
            (x[i], y[i]),
            textcoords="offset points",
            xytext=(0, 10),
            ha="center",
            fontsize=9,
            color="crimson",
        )

    ax.set_xlabel("Year")
    ax.set_ylabel(f"Sum of top-{top_n} word counts")
    ax.set_title(
        f"Top-{top_n} Word Growth — Chronicling America Newspapers\n"
        f"Log-linear fit (R² = {r2:.4f}); outliers at |σ| > {z_thresh}"
    )
    ax.yaxis.set_major_formatter(
        mticker.FuncFormatter(lambda v, _: f"{v / 1e9:.1f}B" if v >= 1e9 else f"{v / 1e6:.0f}M")
    )
    ax.legend()
    fig.tight_layout()
    fig.savefig(output, dpi=150)
    print(f"Saved to {output}", file=sys.stderr)
    subprocess.run(["open", str(output)])


# ── CLI ───────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Summary statistics from counts.db."
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=Path("output/counts.db"),
        help="Path to counts.db (default: output/counts.db)",
    )
    parser.add_argument(
        "--no-quantiles",
        dest="quantiles",
        action="store_false",
        default=True,
        help="Skip per-year word-frequency quantiles (slow on large databases)",
    )
    parser.add_argument(
        "--top-n",
        type=int,
        default=100,
        metavar="N",
        help="Number of top words for outlier analysis (default: 100)",
    )
    parser.add_argument(
        "--z-thresh",
        type=float,
        default=2.0,
        metavar="Z",
        help="Standardized-residual threshold for flagging outlier years (default: 2.0)",
    )
    args = parser.parse_args()

    plots_dir = Path("plots")
    plots_dir.mkdir(exist_ok=True)

    conn = open_db(args.db)
    ensure_year_totals(conn)
    totals: dict[int, int] = dict(
        conn.execute("SELECT year, total FROM year_totals ORDER BY year").fetchall()
    )
    years = sorted(totals)

    # 1 ── year totals
    print_year_totals_table(totals)
    plot_year_totals(totals, plots_dir / "year_totals.png")

    # 2 ── per-year quantiles
    if args.quantiles:
        print(
            "\nComputing per-year word-frequency quantiles "
            "(reads full table — this may take several minutes)…",
            file=sys.stderr,
        )
        qrows = compute_per_year_quantiles(conn, years)
        print_quantile_table(qrows)
    else:
        print("\n[Per-year quantiles skipped; re-run without --no-quantiles]")

    # 3 ── outlier years
    analyze_outlier_years(
        conn,
        totals,
        plots_dir / f"top{args.top_n}_outliers.png",
        top_n=args.top_n,
        z_thresh=args.z_thresh,
    )

    conn.close()


if __name__ == "__main__":
    main()
