"""
Monthly change history (scraper/changes_store.py): rows land in their
change_date month's file, the history reads back complete and in order, and
the one-time split of the old single all_changes.csv loses nothing.
"""

import csv
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import changes_store  # noqa: E402
import comparator  # noqa: E402
from changes_store import append_changes, iter_changes, month_files, split_legacy  # noqa: E402

COLUMNS = comparator.CHANGE_COLUMNS
BOM = b"\xef\xbb\xbf"


def row(date, listing_id, change_type="new", first_seen=""):
    return {"change_date": date, "change_type": change_type, "listing_id": listing_id,
            "first_seen_at": first_seen}


def as_tuples(rows):
    return [(r["change_date"], r["listing_id"], r["change_type"]) for r in rows]


def test_rows_go_to_their_month_and_read_back_in_order(tmp_path):
    first = [row("2026-11-30", "a"), row("2026-12-01", "b")]
    second = [row("2026-12-02", "c"), row("2027-01-01", "d")]
    append_changes(first, COLUMNS, str(tmp_path))
    append_changes(second, COLUMNS, str(tmp_path))

    names = [os.path.basename(p) for p in month_files(str(tmp_path))]
    assert names == ["all_changes_2026-11.csv", "all_changes_2026-12.csv", "all_changes_2027-01.csv"]
    assert as_tuples(iter_changes(str(tmp_path))) == as_tuples(first + second)


def test_appending_keeps_one_header_and_one_bom_per_file(tmp_path):
    append_changes([row("2026-12-01", "a")], COLUMNS, str(tmp_path))
    append_changes([row("2026-12-02", "b")], COLUMNS, str(tmp_path))
    data = open(changes_store.month_path("2026-12", str(tmp_path)), "rb").read()
    assert data.startswith(BOM) and data.count(BOM) == 1      # Excel-friendly, not corrupted by appends
    assert data.count(b"change_date,change_type") == 1


def test_row_without_a_valid_change_date_writes_nothing(tmp_path):
    with pytest.raises(ValueError):
        append_changes([row("2026-12-01", "ok"), row("", "bad")], COLUMNS, str(tmp_path))
    assert month_files(str(tmp_path)) == []


def write_legacy(path, rows):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def test_split_legacy_keeps_every_row_and_removes_the_old_file(tmp_path):
    legacy = tmp_path / "all_changes.csv"
    rows = [row("2026-05-31", "a"), row("2026-06-01", "b", "removed"), row("2026-06-15", "c"),
            row("2026-07-01", "a", "price_changed")]
    write_legacy(legacy, rows)
    monthly = tmp_path / "monthly"

    counts = split_legacy(str(legacy), str(monthly))

    assert counts == {"2026-05": 1, "2026-06": 2, "2026-07": 1}
    assert as_tuples(iter_changes(str(monthly))) == as_tuples(rows)
    assert not legacy.exists()


def test_split_legacy_refuses_to_run_twice(tmp_path):
    monthly = tmp_path / "monthly"
    append_changes([row("2026-06-01", "x")], COLUMNS, str(monthly))
    legacy = tmp_path / "all_changes.csv"
    write_legacy(legacy, [row("2026-06-01", "x")])
    with pytest.raises(FileExistsError):
        split_legacy(str(legacy), str(monthly))
    assert legacy.exists()                                     # nothing deleted
    assert len(list(iter_changes(str(monthly)))) == 1          # nothing duplicated


def test_first_seen_comes_from_the_earliest_month(tmp_path):
    append_changes([row("2026-12-01", "a", "price_changed", "2026-12-01T00:00:00Z")], COLUMNS, str(tmp_path))
    append_changes([row("2026-06-01", "a", "new", "2026-06-01T00:00:00Z")], COLUMNS, str(tmp_path))
    assert comparator.load_first_seen(str(tmp_path)) == {"a": "2026-06-01T00:00:00Z"}
