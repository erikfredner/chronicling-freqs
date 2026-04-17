"""Text tokenization and archive word counting."""

import os
import re
import tarfile
import tempfile
from collections import Counter
from multiprocessing import Pool
from pathlib import Path

from tqdm import tqdm

_WORD_RE = re.compile(r"[a-z]+")


def tokenize(text: str) -> list[str]:
    """Return lowercase alphabetic tokens from text."""
    return _WORD_RE.findall(text.lower())


# Module-level function required for multiprocessing pickling.
def _count_file(args: tuple[str, str, int | None]) -> tuple[int, Counter]:
    """Read one ocr.txt file and return (year, word Counter).

    args = (absolute_path_str, extract_root_str, max_year). Year is extracted
    from the first path component relative to the extract root. Files whose
    year exceeds max_year are skipped without reading.
    """
    path_str, root_str, max_year = args
    path = Path(path_str)
    root = Path(root_str)
    try:
        parts = path.relative_to(root).parts
        year_str = next((p for p in parts if p.isdigit() and len(p) == 4), None)
        if year_str is None:
            return -1, Counter()
        year = int(year_str)
    except (ValueError, IndexError):
        return -1, Counter()
    if max_year is not None and year > max_year:
        return -1, Counter()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return year, Counter()
    return year, Counter(_WORD_RE.findall(text.lower()))


def count_archive_by_year(
    archive_path: Path,
    workers: int | None = None,
    max_year: int | None = None,
) -> dict[int, Counter]:
    """Extract a .tar.bz2 archive, count words per year, clean up, return results.

    Uses multiprocessing to count words across OCR files in parallel.
    The extracted directory is always removed, even on error.

    Returns {year: Counter(word -> count)}.
    """
    if workers is None or workers <= 0:
        workers = os.cpu_count() or 1

    # Extract to a sibling temp dir (same filesystem avoids copy overhead).
    with tempfile.TemporaryDirectory(dir=archive_path.parent) as tmp:
        tmp_path = Path(tmp)

        with tarfile.open(archive_path, "r:bz2") as tar:
            tar.extractall(tmp_path, filter="data")

        ocr_paths = list(tmp_path.rglob("ocr.txt"))
        args = [(str(p), str(tmp_path), max_year) for p in ocr_paths]

        year_counts: dict[int, Counter] = {}
        with Pool(workers) as pool:
            for year, counter in tqdm(
                pool.imap_unordered(_count_file, args, chunksize=200),
                total=len(ocr_paths),
                desc="  files",
                unit="file",
                leave=False,
            ):
                if year < 0:
                    continue
                if year in year_counts:
                    year_counts[year].update(counter)
                else:
                    year_counts[year] = counter

    return year_counts
