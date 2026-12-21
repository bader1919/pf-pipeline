"""
PropertyFinder Bahrain -- cumulative change history, one CSV per month.

  data/changes/monthly/all_changes_YYYY-MM.csv

Rows go to the file of their `change_date` month. Every file has the header
and the same columns as the daily delta files (comparator.CHANGE_COLUMNS),
UTF-8 with BOM like every other CSV in the repo (Excel opens it cleanly).

Why monthly: the single data/changes/all_changes.csv passed GitHub's 100 MB
file limit (2026-12-20) and every data commit was rejected. The biggest month
so far is ~30 MB.

Reading the whole history:
  Python:        changes_store.iter_changes()
  DuckDB / dbt:  read_csv('data/changes/monthly/all_changes_*.csv', header=true, all_varchar=true)

One-time migration of an old single file:
  python scraper/changes_store.py --split-legacy
"""

import argparse
import csv
import glob
import os
import re
import sys

CHANGES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "changes")
MONTHLY_DIR = os.path.join(CHANGES_DIR, "monthly")
LEGACY_FILE = os.path.join(CHANGES_DIR, "all_changes.csv")

FILE_PREFIX = "all_changes_"
ENCODING = "utf-8-sig"
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def month_of(row: dict) -> str:
    """'YYYY-MM' of a change row. A row without a valid change_date is a bug upstream."""
    change_date = row.get("change_date") or ""
    if not _DATE_RE.fullmatch(change_date):
        raise ValueError(f"change row has no valid change_date: {change_date!r} "
                         f"(listing_id={row.get('listing_id')!r})")
    return change_date[:7]


def month_path(month: str, monthly_dir: str = MONTHLY_DIR) -> str:
    return os.path.join(monthly_dir, f"{FILE_PREFIX}{month}.csv")


def month_files(monthly_dir: str = MONTHLY_DIR) -> list:
    """Monthly history files, oldest first."""
    pattern = os.path.join(monthly_dir, f"{FILE_PREFIX}[0-9][0-9][0-9][0-9]-[0-9][0-9].csv")
    return sorted(glob.glob(pattern))


def iter_changes(monthly_dir: str = MONTHLY_DIR):
    """Every change row as a dict, oldest month first, append order within a month."""
    for path in month_files(monthly_dir):
        with open(path, encoding=ENCODING, newline="") as f:
            yield from csv.DictReader(f)


def append_changes(rows: list, columns: list, monthly_dir: str = MONTHLY_DIR) -> list:
    """Append rows to their month's file (header written for a new file). Returns paths written."""
    by_month = {}
    for row in rows:
        by_month.setdefault(month_of(row), []).append(row)
    if not by_month:
        return []
    os.makedirs(monthly_dir, exist_ok=True)
    written = []
    for month in sorted(by_month):
        path = month_path(month, monthly_dir)
        write_header = not os.path.exists(path)
        with open(path, "a", newline="", encoding=ENCODING) as f:
            writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
            if write_header:
                writer.writeheader()
            writer.writerows(by_month[month])
        written.append(path)
    return written


def split_legacy(legacy_file: str = LEGACY_FILE, monthly_dir: str = MONTHLY_DIR) -> dict:
    """
    Stream the old single file into monthly files, verify the row count, then
    delete it. Refuses if monthly files already exist (that would duplicate rows).
    Returns {month: rows}.
    """
    if not os.path.exists(legacy_file):
        raise FileNotFoundError(legacy_file)
    if month_files(monthly_dir):
        raise FileExistsError(f"{monthly_dir} already has monthly files -- "
                              "refusing to split again (rows would be duplicated)")
    os.makedirs(monthly_dir, exist_ok=True)
    counts, handles, writers = {}, {}, {}
    try:
        with open(legacy_file, encoding=ENCODING, newline="") as src:
            reader = csv.DictReader(src)
            columns = reader.fieldnames
            if not columns:
                raise ValueError(f"{legacy_file} has no header row")
            for row in reader:
                month = month_of(row)
                if month not in writers:
                    handles[month] = open(month_path(month, monthly_dir), "w", newline="", encoding=ENCODING)
                    writers[month] = csv.DictWriter(handles[month], fieldnames=columns)
                    writers[month].writeheader()
                writers[month].writerow(row)
                counts[month] = counts.get(month, 0) + 1
    finally:
        for handle in handles.values():
            handle.close()
    migrated = sum(1 for _ in iter_changes(monthly_dir))
    if migrated != sum(counts.values()):
        raise RuntimeError(f"split wrote {migrated} rows but read {sum(counts.values())}; "
                           f"{legacy_file} kept")
    os.remove(legacy_file)
    return counts


def main():
    parser = argparse.ArgumentParser(description="Monthly change-history files")
    parser.add_argument("--split-legacy", action="store_true",
                        help="split data/changes/all_changes.csv into monthly files, then delete it")
    args = parser.parse_args()
    if not args.split_legacy:
        parser.print_help()
        return 0
    counts = split_legacy()
    for month, rows in sorted(counts.items()):
        size_mb = os.path.getsize(month_path(month)) / 1e6
        print(f"  {month}: {rows:>7,} rows  {size_mb:5.1f} MB -> {month_path(month)}")
    print(f"  Total: {sum(counts.values()):,} rows in {len(counts)} files; {LEGACY_FILE} removed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
