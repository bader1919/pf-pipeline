"""
Change history (scraper/changes_store.py): one CSV per day in git, the
accumulated copy rebuilt for R2 (scripts/export_parquet.py --changes).

Contracts: rows land in their change_date's file; a second run on the same
day ADDS to that day's file (it used to overwrite it and 21 days lost their
earlier runs); the history reads back complete and in order; the R2 export
holds exactly the rows of the daily files.
"""

import os
import sys

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "scraper"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import changes_store  # noqa: E402
import comparator  # noqa: E402
from changes_store import append_changes, day_files, iter_changes  # noqa: E402

COLUMNS = comparator.CHANGE_COLUMNS
BOM = b"\xef\xbb\xbf"


def row(date, listing_id, change_type="new", first_seen="", title=""):
    return {"change_date": date, "change_type": change_type, "listing_id": listing_id,
            "first_seen_at": first_seen, "title": title}


def as_tuples(rows):
    return [(r["change_date"], r["listing_id"], r["change_type"]) for r in rows]


def test_rows_go_to_their_day_and_read_back_in_order(tmp_path):
    rows = [row("2026-12-01", "a"), row("2026-12-02", "b"), row("2027-01-01", "c")]
    append_changes(rows, COLUMNS, str(tmp_path))
    names = [os.path.basename(p) for p in day_files(str(tmp_path))]
    assert names == ["2026-12-01.csv", "2026-12-02.csv", "2027-01-01.csv"]
    assert as_tuples(iter_changes(str(tmp_path))) == as_tuples(rows)


def test_second_run_on_the_same_day_keeps_the_first_runs_rows(tmp_path):
    first_run = [row("2026-12-21", "a"), row("2026-12-21", "b", "removed")]
    second_run = [row("2026-12-21", "c", "price_changed")]
    append_changes(first_run, COLUMNS, str(tmp_path))
    append_changes(second_run, COLUMNS, str(tmp_path))
    assert as_tuples(iter_changes(str(tmp_path))) == as_tuples(first_run + second_run)


def test_appending_keeps_one_header_and_one_bom_per_file(tmp_path):
    append_changes([row("2026-12-01", "a")], COLUMNS, str(tmp_path))
    append_changes([row("2026-12-01", "b")], COLUMNS, str(tmp_path))
    data = open(changes_store.day_path("2026-12-01", str(tmp_path)), "rb").read()
    assert data.startswith(BOM) and data.count(BOM) == 1      # Excel-friendly, not corrupted by appends
    assert data.count(b"change_date,change_type") == 1


def test_row_without_a_valid_change_date_writes_nothing(tmp_path):
    with pytest.raises(ValueError):
        append_changes([row("2026-12-01", "ok"), row("", "bad")], COLUMNS, str(tmp_path))
    assert day_files(str(tmp_path)) == []


def test_only_dated_files_count_as_history(tmp_path):
    append_changes([row("2026-12-01", "a")], COLUMNS, str(tmp_path))
    (tmp_path / "notes.csv").write_text("change_date,listing_id\n2026-12-01,zzz\n", encoding="utf-8")
    assert [r["listing_id"] for r in iter_changes(str(tmp_path))] == ["a"]


def test_first_seen_comes_from_the_earliest_day(tmp_path):
    append_changes([row("2026-12-01", "a", "price_changed", "2026-12-01T00:00:00Z")], COLUMNS, str(tmp_path))
    append_changes([row("2026-06-01", "a", "new", "2026-06-01T00:00:00Z")], COLUMNS, str(tmp_path))
    assert comparator.load_first_seen(str(tmp_path)) == {"a": "2026-06-01T00:00:00Z"}


def test_r2_export_holds_exactly_the_daily_rows(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    import export_parquet
    changes = tmp_path / "changes"
    rows = [row("2026-12-01", "a", title='Flat, "sea view"\nJuffair'),   # comma, quote, newline
            row("2026-12-01", "b", "removed"), row("2026-12-02", "c", "price_changed")]
    append_changes(rows, COLUMNS, str(changes))
    out = tmp_path / "out" / "all_changes.parquet"

    assert export_parquet.export_changes(duckdb.connect(), str(changes), out) == 3

    con = duckdb.connect()
    got = con.execute(f"SELECT change_date, listing_id, change_type, title FROM read_parquet('{out.as_posix()}')").fetchall()
    # empty CSV cells become NULL, as in the listings Parquet export
    assert got == [("2026-12-01", "a", "new", 'Flat, "sea view"\nJuffair'),
                   ("2026-12-01", "b", "removed", None),
                   ("2026-12-02", "c", "price_changed", None)]
    columns = [c[0] for c in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{out.as_posix()}')").fetchall()]
    assert columns == COLUMNS                                     # no BOM in the first name, same order
