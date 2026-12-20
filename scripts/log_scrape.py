"""
Append today's scrape result to data/scrape_log.jsonl (committed).

The scraper writes data/raw/manifest.json with the records it collected per
category. This keeps one line per run so the dashboard can show what was
actually collected each day -- not what the leftover CSVs in data/latest/
happen to contain (a 0-listing scrape never overwrites them).

  python scripts/log_scrape.py
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

MANIFEST = Path("data/raw/manifest.json")
LOG = Path("data/scrape_log.jsonl")


def main():
    now = datetime.now(timezone.utc).isoformat()
    entry = {"date": now[:10], "scraped_at": now, "total": 0, "counts": {}}
    if MANIFEST.exists():
        m = json.loads(MANIFEST.read_text(encoding="utf-8"))
        scraped_at = m.get("scraped_at") or now
        entry = {"date": scraped_at[:10], "scraped_at": scraped_at,
                 "total": int(m.get("total") or 0), "counts": m.get("counts") or {}}
    else:
        entry["error"] = "scraper wrote no manifest"
    if os.environ.get("GITHUB_RUN_ID"):
        entry["run_id"] = int(os.environ["GITHUB_RUN_ID"])
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    print(f"scrape log: {entry['date']} -> {entry['total']:,} listings")


if __name__ == "__main__":
    main()
