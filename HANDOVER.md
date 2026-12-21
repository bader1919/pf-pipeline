# PropertyFinder Bahrain Pipeline - Handover Log

**Project:** Real estate data pipeline for Bahrain market intelligence
**Repo:** `bader1919/pf-pipeline`
**Started:** May 30, 2026
**Last Updated:** 2026-06-02

---

## 📋 Quick Reference

**Current Status:** 🟢 **Operational - Timing Study Phase**

**Daily Schedule:**
- **Current:** Timing study (every 4 hours, 7 days)
- **Normal:** Daily at 02:00 UTC (5:00 AM Bahrain) - *temporarily paused*

**Key Files:**
- `scraper/pf_scraper.py` - Main scraper
- `scraper/cleaner.py` - Data cleaning & extraction
- `scraper/quality_gate.py` - Data quality validation
- `scraper/timing_analysis.py` - Timing study analysis
- `.github/workflows/daily_scrape.yml` - Daily pipeline
- `.github/workflows/timing_study.yml` - Timing study

**Data Quality:** 100% (all critical fields complete)

**Total Listings:** ~24,600 (as of June 2026)

---

## 🔄 Change Log

### **2026-12-21 - Change history: daily files in git, accumulated copy in R2**

**Who:** Bader + Github Agent (AI)
**What:** Replaces the monthly split below (decided the same day, never ran in production)

**Changes:**
1. **Layout:** git keeps only `data/changes/YYYY-MM-DD.csv` (that day's changes). The accumulated history is rebuilt every run into `data/parquet_changes/all_changes.parquet` and uploaded to `r2://pf-pipeline/changes/` (`scripts/export_parquet.py --changes`; checks the Parquet row count against the daily files before writing). `data/changes/monthly/` removed.
2. **Bug fix:** a second comparator run on the same day OVERWROTE that day's file (`write_daily_csv` opened it with "w"). 21 days (2026-05-31 .. 2026-11-14, mostly the June timing study) kept only their last run. Now `changes_store.append_changes` appends.
3. **Restore:** those 21 daily files were rebuilt from the old cumulative history: +75,255 rows. Every existing daily row was already in the history (each daily file = that day's last run). Daily files now hold 267,095 rows with a content hash identical to the cumulative history.
4. Readers (comparator `first_seen`, reporter, quality gate, dashboard) read the daily files through `changes_store.iter_changes()`.

**Status:** Tests 28/28. E2E on a copy of real data: two comparator runs on the same day both kept; older days untouched; reporter/quality gate/dashboard totals unchanged (267,095). Change Parquet: 267,095 rows, 6.7 MB.

**Files Modified:** `scraper/changes_store.py`, `scraper/comparator.py`, `scraper/reporter.py`, `scraper/quality_gate.py`, `scripts/export_parquet.py`, `.github/workflows/daily_scrape.yml`, `.gitignore`, `tests/test_changes_store.py`, `README.md`, `AGENTS.md`, `skills/propertyfinder-pipeline/SKILL.md`, `HANDOVER.md`, `data/changes/` (21 days restored, `monthly/` removed)

---

### **2026-12-21 - Change history split by month (GitHub 100 MB limit)** *(superseded by the entry above)*

**Who:** Bader + Github Agent (AI)
**What:** `data/changes/all_changes.csv` -> `data/changes/monthly/all_changes_YYYY-MM.csv`

**Changes:**
1. **Monthly history files**
   - Issue: `all_changes.csv` reached 102 MB on the 2026-12-20 run; GitHub rejects files > 100 MB, so "Commit data" failed (GH001) even though scrape/clean/R2 succeeded
   - Solution: one file per `change_date` month, same 40 columns + header in each, UTF-8 BOM, CRLF. New module `scraper/changes_store.py` (`iter_changes`, `append_changes`, `split_legacy`); comparator, reporter, quality gate and dashboard all read through it. Workflow summary counts across the monthly files.
   - Migration: 267,095 rows split into 7 files (2026-05..2026-11, 4-32 MB); content hash identical before/after, `first_seen` map identical, old file deleted
   - Ready for dbt: DuckDB/dbt source = `read_csv('data/changes/monthly/all_changes_*.csv')`
2. **Fix:** quality gate `changes.latest_date` read a non-existent `date` column (always empty); now the max `change_date`

**Status:** Tests 27/27 (6 new in `tests/test_changes_store.py`); comparator E2E on a copy of real data appended to `all_changes_2026-12.csv` and left older months untouched. The next run diffs against the 2026-11-17 snapshot, so expect one large catch-up month (~25k rows, ~10 MB) -- real churn, not an error.

**Files Modified:** `scraper/changes_store.py` (new), `scraper/comparator.py`, `scraper/reporter.py`, `scraper/quality_gate.py`, `scripts/update_dashboard.py`, `.github/workflows/daily_scrape.yml`, `tests/test_changes_store.py` (new), `README.md`, `AGENTS.md`, `skills/propertyfinder-pipeline/SKILL.md`, `HANDOVER.md`, `data/changes/` (split)

---

### **2026-12-20 - Faster scraper (Playwright hybrid) + AGENTS.md**

**Who:** Bader + Github Agent (AI)
**What:** Scrape time ~2h 9m -> ~50-60 min; agent docs consolidated in AGENTS.md

**Changes:**
1. **Hybrid fetching**
   - Issue: first Playwright run rendered every page in the browser -> 2h 9m scrape (was 10-15 min before the WAF)
   - Solution: the browser only passes the AWS WAF challenge (first page of each category); every other page is a plain HTTP GET via `context.request` with the browser's cookies, `__NEXT_DATA__` read from the HTML. Same 1-2s polite delay, still sequential. Challenge -> one browser refresh + retry; other failures -> browser fallback for that page. Log line `Pages fetched: ...` shows the split.
   - Live test: 36 pages via HTTP, 3 via browser, ~2.7s/page incl. delay, output unchanged (cleaner ran unmodified)
2. **Docs**
   - `CLAUDE.md` renamed to `AGENTS.md` (single source of truth); new `CLAUDE.md` only imports it (`@AGENTS.md`)
   - `skills/propertyfinder-pipeline/SKILL.md` refreshed (stale timing-study status, 4-worker scraper, "no tests"), WAF debugging section added

**Why:** Requested by Bader; the browser-only run was ~2x slower than needed.

**Status:** Unit tests 21/21; live smoke OK. The first full run will still fail at "Commit data" until `all_changes.csv` (102 MB > GitHub's 100 MB limit) is split per month -- Bader is handling that.

**Files Modified:** `scraper/pf_scraper.py`, `tests/test_pf_scraper.py`, `AGENTS.md` (was `CLAUDE.md`), `CLAUDE.md` (new pointer), `skills/propertyfinder-pipeline/SKILL.md`, `.claude/skills/pipeline-ops/SKILL.md`, `HANDOVER.md`

---

### **2026-12-20 - Scraper moved to Playwright (AWS WAF challenge)**

**Who:** Bader + Github Agent (AI)
**What:** Scraper loads pages in headless Chromium so the AWS WAF JavaScript challenge completes

**Changes:**
1. **AWS WAF challenge**
   - Issue: since 2026-11-18 plain HTTP gets an empty `202` + `x-amzn-waf-action: challenge` -> 0 listings every day
   - Solution: `pf_scraper.py` uses one Playwright Chromium browser/context for all categories; waits for `script#__NEXT_DATA__`; cookies persist in `data/waf_state.json` (gitignored). `/_next/data` JSON pagination is tried and falls back to `page.goto` (PF currently answers it with 403). CAPTCHA or repeated 403 -> clear error, exit 1. No CAPTCHA solving.
2. **Per-category gate**
   - A category that fails or returns 0 records gets no raw file, is listed under `failed_categories` in `manifest.json`, and the scraper exits 1
3. **Agents category fixed**
   - Agents had silently scraped 0 (data moved to `pageProps.agents.data`, 20/page); now ~374 agents -> `data/latest/agents.csv` (not in `all_listings.csv`)

4. **Commercial sale entry URL**
   - Issue: PF now answers the generic `/en/search?c=3&fu=0&ob=mr` route with HTTP 403 (CloudFront error page, any IP)
   - Solution: use `/en/commercial-buy/properties-for-sale.html` -- its `filtersValueFromQuery` is identical (category_id=3, furnished=0, sort=mr). Site total is ~397 vs 127 rows in the last good run (2026-11-17), so expect a one-off jump in commercial_sale

**Why:** Pipeline had collected 0 listings since 2026-11-18.

**Status:** Live smoke-tested (3 categories, 2 pages each); full run takes ~1.5-2 h, so the workflow timeout was raised to 300 min.

**Files Modified:** `scraper/pf_scraper.py`, `scraper/requirements.txt`, `.gitignore`, `.github/workflows/daily_scrape.yml`, `CLAUDE.md`, `tests/test_pf_scraper.py` (new)

**Next Steps:** Trigger `daily_scrape.yml` manually and confirm ~25-30k listings.

---

### **2026-06-02 - Timing Study Phase & Quality System**

**Who:** Bader + Claude (AI)
**What:** Complete pipeline overhaul and timing study launch

**Changes:**
1. **Fixed Critical Data Extraction Bugs**
   - Issue: Nested JSON structure not properly extracted
   - Problem: `property` object and `coordinates.lat/lon` were nested
   - Impact: All CSV fields were empty despite successful scraping
   - Solution: Updated `cleaner.py` to extract nested objects correctly
   - Result: Data quality 0% → 100%

2. **Added Quality Gate System**
   - Created `scraper/quality_gate.py`
   - Validates 5 critical fields (95% threshold)
   - GitHub Actions integration with continue-on-error
   - Generates JSON + Markdown reports
   - Exit code 1 on failure (blocks bad data in normal mode)
   - Quality status in commit messages

3. **Launched 1-Week Timing Study**
   - Created `.github/workflows/timing_study.yml`
   - Runs every 4 hours (6x/day) for 7 days
   - Tracks activity patterns across 6 time windows
   - Will identify optimal daily scrape time
   - Daily scrape temporarily paused during study
   - Analysis script: `scraper/timing_analysis.py`

4. **Updated GitHub Actions**
   - Added quality gate step to daily scrape
   - Integrated quality reports in commits
   - Created timing study workflow
   - Disabled daily schedule during study

**Why:** User discovered data was empty despite successful scraping. Investigation revealed extraction logic bug. Quality system added to prevent future issues. Timing study to find optimal scrape time instead of assuming.

**Status:**
- ✅ Data extraction fixed
- ✅ Quality system deployed
- ✅ Timing study running (June 2-9, 2026)
- ✅ Daily scrape paused (resumes after study)

**Files Modified:**
- `scraper/cleaner.py` (extraction fix)
- `scraper/quality_gate.py` (new)
- `scraper/timing_analysis.py` (new)
- `.github/workflows/daily_scrape.yml` (quality integration)
- `.github/workflows/timing_study.yml` (new)
- `TIMING_STUDY_README.md` (new)

**Next Steps:**
- June 9: Review timing study results
- Update daily scrape to optimal time
- Resume normal daily operations

---

### **2026-06-01 - Initial Pipeline & Data Quality Crisis**

**Who:** Bader + Claude (AI)
**What:** Pipeline setup and critical data quality discovery

**Changes:**
1. **Initial Pipeline Structure**
   - 3-stage pipeline: scrape → clean → compare
   - GitHub Actions automation (daily at 02:00 UTC)
   - CSV outputs for Power BI integration
   - Change tracking system

2. **Data Quality Crisis**
   - Issue: All CSV fields empty despite 24,607 listings
   - Discovery: User tested data manually
   - Problem: Cleaner producing structurally valid CSVs with empty content
   - Misleading: Reporter showing "100% data completeness"
   - Impact: No usable data for Power BI dashboard

3. **Root Cause Investigation**
   - Raw JSON verified complete (rich data present)
   - Cleaner logic bug identified
   - Nested structure not properly handled

**Why:** User requested comprehensive dashboard for Bahrain market. Pipeline setup completed, but data quality issue discovered during testing.

**Status:**
- ❌ Data extraction broken (identified but not fixed)
- ✅ Pipeline structure operational
- ❌ Quality validation missing

**Key Learning:**
- User feedback: "did you test the data? all values are 0 are empty"
- Critical lesson: Structural validation ≠ Content quality validation
- Need: Quality gate system

---

### **2026-05-30 - Project Inception**

**Who:** Bader
**What:** Initial project setup and requirements

**Requirements:**
- Comprehensive Bahrain real estate market dashboard
- Story-telling format anyone can understand
- Map integration with modern design
- Aged/price trends data
- Agents/brokers tables
- See "the story first" before diving into details

**Initial Decisions:**
- GitHub Actions for automation (02:00 UTC daily)
- CSV format for Power BI integration
- Change tracking for market dynamics
- 6 categories: residential rent/sale, commercial rent/sale, new projects, agents

**Status:**
- ✅ Requirements defined
- ✅ Technical approach decided
- ⏳ Implementation pending

---

## 🛠️ Technical Architecture

**Pipeline Stages:**
```
1. SCRAPE (pf_scraper.py)
   ├─ Discovery: Find subcategory URLs
   ├─ Scrape: Fetch listing data (4 workers, rate limited)
   └─ Output: Raw JSON (data/raw/)

2. CLEAN (cleaner.py)
   ├─ Flatten: Extract nested JSON → flat CSV
   ├─ Validate: Check data quality
   └─ Output: Clean CSVs (data/latest/)

3. COMPARE (comparator.py)
   ├─ Diff: Today vs yesterday
   ├─ Track: New/removed/price changes
   └─ Output: Change logs (data/changes/)

4. QUALITY GATE (quality_gate.py)
   ├─ Validate: Critical field completeness
   ├─ Report: Generate JSON + Markdown
   └─ Gate: Block bad data (exit code 1)

5. REPORT (reporter.py)
   ├─ Analyze: Pipeline health
   ├─ Report: Comprehensive statistics
   └─ Output: latest_report.json
```

**Data Schema:**
- 114 columns for listings
- 120 columns for projects
- Matches n8n pf_listings table structure
- All fields preserved during cleaning

**Rate Limiting:**
- 4 concurrent workers
- 0.5s base delay + 0.5s jitter
- ~120 requests/minute
- Respectful of PropertyFinder servers

**Quality Thresholds:**
- 95% critical field completeness
- Max 10% missing prices
- Max 10% missing locations
- Minimum 20,000 listings
- At least 4 categories with data

---

## 📊 Data Quality Status

**Current Quality:** 100%
- listing_id: 100%
- price_value: 100%
- latitude: 100%
- longitude: 100%
- title: 100%

**Historical Issues:**
- **2026-06-01:** Empty data (0% quality) - FIXED
- **Root cause:** Nested JSON extraction bug

**Quality Measures:**
- Critical field validation (5 fields)
- Statistical sanity checks (price ranges)
- Row count validation
- Per-category validation

---

## 🔧 Known Issues & Workarounds

**No Current Issues**

**Resolved Issues:**
- ~~Empty CSV data (nested extraction)~~ - Fixed 2026-06-02
- ~~Missing location coordinates (nested coordinates)~~ - Fixed 2026-06-02
- ~~No quality validation~~ - Fixed 2026-06-02
- ~~Unknown optimal scrape time~~ - Timing study in progress

---

## 🚀 Next Steps & Roadmap

**Immediate (This Week):**
- ⏳ **June 2-9:** Timing study running
- ⏳ **June 9:** Analyze timing results
- ⏳ **June 9:** Update daily scrape schedule
- ⏳ **June 9:** Resume normal daily operations

**Short-term (Next 2 Weeks):**
- ⏳ Create Power BI dashboard integration
- ⏳ Add email notifications on quality failures
- ⏳ Implement price trends collection (currently disabled)
- ⏳ Add agents/brokers analysis

**Medium-term (Next Month):**
- ⏳ Historical data analysis
- ⏳ Market trend reports
- ⏳ API for external access
- ⏳ Real-time listing alerts

**Long-term:**
- ⏳ Machine learning price predictions
- ⏳ Market anomaly detection
- ⏳ Automated insights
- ⏳ Multi-country expansion

---

## 📞 Contact & Support

**Owner:** Bader
**Repository:** https://github.com/bader1919/pf-pipeline
**AI Assistant:** Claude (Anthropic)

**Getting Started:**
```bash
# Install dependencies
pip install -r scraper/requirements.txt

# Run pipeline locally
python scraper/pf_scraper.py      # Step 1: Scrape
python scraper/cleaner.py          # Step 2: Clean
python scraper/comparator.py       # Step 3: Compare
python scraper/quality_gate.py     # Step 4: Quality check
python scraper/reporter.py         # Step 5: Report
```

**Common Commands:**
```bash
# Check quality status
python scraper/quality_gate.py --detailed

# View timing study progress
python scraper/timing_analysis.py --analyze-only

# Generate comprehensive report
python scraper/reporter.py
```

---

## 📝 How to Update This Log

### Automatic Updates (GitHub Actions)

Both GitHub Actions workflows automatically update this log after every run:

```bash
# Daily scrape workflow updates with:
- Event type: "Daily Scrape"
- Status: quality_gate outcome (success/failure)
- Details: listings count, quality score

# Timing study workflow updates with:
- Event type: "Timing Study"
- Status: run completion
- Details: study metrics
```

**Auto-update format:** Simple one-line entries in Change Log section.

### Manual Updates (You or AI)

**When to Update Manually:**
- After any significant code changes
- When bugs are found or fixed
- When requirements change
- After pipeline modifications
- When new features are added
- When you make manual changes

**Format:**
```markdown
### **YYYY-MM-DD - Brief Title**

**Who:** Your Name / AI Name
**What:** One-line summary

**Changes:**
1. **Specific change**
   - Issue: What problem
   - Solution: How fixed
   - Result: Outcome

**Why:** Reason for changes

**Status:** Current state

**Files Modified:** List of files

**Next Steps:** What to do next
```

**Manual update command:**
```bash
python scraper/update_handover.py --event "Bug Fix" --what "Fixed data extraction bug" --status "Completed"
```

**Golden Rule:** Update this log BEFORE pushing to GitHub. Future you (or anyone else) will thank you!

### Update Guidelines

**DO update for:**
- Code changes (bug fixes, new features)
- Pipeline modifications
- Data quality issues
- Configuration changes
- Dependencies updates
- Documentation changes
- Important discoveries

**DON'T update for:**
- Every single commit (auto-handled)
- Minor typo fixes
- Comment changes
- Formatting changes

**Best Practices:**
- Be specific about what changed and why
- Include file names
- Note any impact on data quality
- Reference related issues
- Think: "What would I need to know if I took over this project?"

---

## 🔍 Debugging Guide

**If pipeline fails:**
1. Check GitHub Actions run logs
2. Run quality gate: `python scraper/quality_gate.py --detailed`
3. Check raw data: `data/raw/*.json`
4. Verify cleaner output: `data/latest/*.csv`

**If data looks wrong:**
1. Check quality report: `data/latest/quality_report.md`
2. Verify raw JSON structure hasn't changed
3. Test cleaner manually with small sample
4. Check API changes on PropertyFinder

**If quality gate fails:**
1. Review violation details in quality_report.json
2. Identify which threshold failed
3. Determine if data issue or threshold too strict
4. Fix data or adjust thresholds as needed

---

## 📚 Documentation

**Key Files:**
- `AGENTS.md` - AI agent guidance (`CLAUDE.md` just imports it)
- `TIMING_STUDY_README.md` - Timing study details
- `HANDOVER.md` - This file (project handover)

**External Resources:**
- PropertyFinder Bahrain: https://www.propertyfinder.bh
- Power BI Documentation: https://docs.microsoft.com/power-bi
- GitHub Actions Docs: https://docs.github.com/actions

---

*This log should be updated after every significant change to maintain project continuity.*
