# PropertyFinder BH — Market Intelligence Pipeline

Daily automated scrape of all PropertyFinder Bahrain listings (~25-30k).
Tracks every new listing, removal (sold/rented), and price change over time.

**Live dashboard:** [bader1919.github.io/pf-pipeline/dashboard/](https://bader1919.github.io/pf-pipeline/dashboard/)

`master` is the live branch. `v1` is an archival snapshot from 2026-06-25 (pre `node_modules`/`.playwright-cli` cleanup) — not maintained.

## What it does

Every day at 20:00 UTC the pipeline:

1. **Scrapes** 6 categories via dynamic subcategory discovery — residential rent/sale, commercial rent/sale, new projects, agents
2. **Cleans** every field into flat 116-column CSVs (nothing dropped)
3. **Compares** today vs yesterday and records what changed
4. **Archives** raw JSON (gzip) and Parquet to Cloudflare R2 — not to git, which keeps the repo small
5. **Updates** the dashboard at the link above

## Output files (committed to this repo)

| File | Description |
|---|---|
| `data/latest/all_listings.csv` | Full current snapshot — every active listing today |
| `data/latest/*.csv` | Per-category snapshots |
| `r2://pf-pipeline/changes/all_changes.parquet` | Accumulated change log (all days), rebuilt every run — core demand intelligence |
| `data/changes/YYYY-MM-DD.csv` | Daily delta |
| `dashboard/data.json` | Dashboard data (auto-generated) |

## Demand analysis with the change log

Git keeps one file per day (`data/changes/YYYY-MM-DD.csv`, only that day's changes; a second run the same day adds to it). The accumulated history lives in Cloudflare R2 as one Parquet file, rebuilt from the daily files on every run, so it can always be regenerated from git.

```sql
-- DuckDB / dbt-duckdb source (R2)
select * from read_parquet('r2://pf-pipeline/changes/all_changes.parquet')
-- or locally, straight from the daily files
select * from read_csv('data/changes/20*-*-*.csv', header = true, all_varchar = true, union_by_name = true)
```

In Python: `changes_store.iter_changes()` (`scraper/changes_store.py`). Rebuild the Parquet locally: `python scripts/export_parquet.py --changes`.

| `change_type` | What it means |
|---|---|
| `new` | Listing appeared — new supply entering market |
| `removed` | Listing gone — likely sold or rented (demand absorbed) |
| `price_changed` | Price moved — market pressure signal |

Key analysis fields: `days_on_market`, `price_delta`, `price_delta_pct`, `community`, `area_name`, `category_name`

## Power BI setup

Connect Power BI via GitHub raw URL + Personal Access Token:

1. GitHub → Settings → Developer Settings → Fine-grained tokens → Contents: Read (this repo)
2. Power BI → Get Data → Web → Advanced
3. URL: `https://raw.githubusercontent.com/bader1919/pf-pipeline/master/data/latest/all_listings.csv`
4. Header: `Authorization` = `token YOUR_PAT`

## Local run

```bash
pip install -r scraper/requirements.txt
python -m playwright install chromium

python scraper/pf_scraper.py    # ~50-60 min
python scraper/cleaner.py
python scraper/comparator.py
python scraper/reporter.py
python scraper/quality_gate.py
python scripts/update_dashboard.py
```

## Re-clean from archive

If the cleaner logic changes, past data can be re-processed from the compressed archive in R2:

```bash
DATE=2026-06-09
python scripts/r2.py download raw_archive/$DATE data/raw_archive/$DATE   # needs the R2_* keys
mkdir -p data/raw
for f in data/raw_archive/$DATE/*.json.gz; do
  gzip -d -c "$f" > "data/raw/$(basename $f .gz)"
done
python scraper/cleaner.py
```
