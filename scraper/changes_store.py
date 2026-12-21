"""
PropertyFinder Bahrain -- change history: one CSV per day in git, the
accumulated history in Cloudflare R2.

  data/changes/YYYY-MM-DD.csv               every change row of that change_date (git)
  r2://pf-pipeline/changes/all_changes.parquet  all days in one file, rebuilt every
                                            run from the daily files
                                            (scripts/export_parquet.py --changes)

Each day file has the header and comparator.CHANGE_COLUMNS, UTF-8 with BOM.
A second run on the same day APPENDS to that day's file: before 2026-12-21
it overwrote it, and 21 days lost their earlier runs' rows (restored from the
old cumulative all_changes.csv, which also hit GitHub's 100 MB file limit and
was retired).

The daily files are the complete record, so the R2 copy can always be rebuilt.

Reading the whole history:
  Python:        changes_store.iter_changes()
  DuckDB / dbt:  read_parquet('r2://pf-pipeline/changes/all_changes.parquet')
                 or locally read_csv('data/changes/20*-*-*.csv', header=true, all_varchar=true)
"""

import csv
import glob
import os
import re

CHANGES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "changes")
DAY_GLOB = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].csv"
ENCODING = "utf-8-sig"
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def day_of(row: dict) -> str:
    """change_date of a change row. A row without a valid one is a bug upstream."""
    change_date = row.get("change_date") or ""
    if not _DATE_RE.fullmatch(change_date):
        raise ValueError(f"change row has no valid change_date: {change_date!r} "
                         f"(listing_id={row.get('listing_id')!r})")
    return change_date


def day_path(day: str, changes_dir: str = CHANGES_DIR) -> str:
    return os.path.join(changes_dir, f"{day}.csv")


def day_files(changes_dir: str = CHANGES_DIR) -> list:
    """Daily change files, oldest first."""
    return sorted(glob.glob(os.path.join(changes_dir, DAY_GLOB)))


def iter_changes(changes_dir: str = CHANGES_DIR):
    """Every change row as a dict, oldest day first, run order within a day."""
    for path in day_files(changes_dir):
        with open(path, encoding=ENCODING, newline="") as f:
            yield from csv.DictReader(f)


def append_changes(rows: list, columns: list, changes_dir: str = CHANGES_DIR) -> list:
    """Append rows to their change_date's file (header for a new file). Returns paths written."""
    by_day = {}
    for row in rows:
        by_day.setdefault(day_of(row), []).append(row)
    if not by_day:
        return []
    os.makedirs(changes_dir, exist_ok=True)
    written = []
    for day in sorted(by_day):
        path = day_path(day, changes_dir)
        write_header = not os.path.exists(path)
        with open(path, "a", newline="", encoding=ENCODING) as f:
            writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
            if write_header:
                writer.writeheader()
            writer.writerows(by_day[day])
        written.append(path)
    return written
