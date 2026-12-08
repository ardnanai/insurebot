# Insurebot

Lead engine for Beagle: finds Dallas County multifamily properties (50+ units)
that just changed hands, scores them, and alerts you on Telegram.

Built one module at a time. Done so far:

| Module | File | Status |
| --- | --- | --- |
| 1. DCAD downloader + sale detection | `insurebot/dcad.py` | Live. All DCAD columns confirmed by `inspect` on 2026-12-08 |
| 2. Enrichment (buyer portfolio, LLC records, research links) | `insurebot/enrich.py` | Built, unit-tested offline. Runs automatically after every scan/backfill |
| 3. Scoring | | |
| 4. Telegram bot | | |
| 5. Google Sheet logging | | |

## What module 1 does

1. Downloads DCAD's "Most Current Ownership" ZIP (free, public).
2. Keeps only multifamily accounts: state property code starting with `B`, or any account with a unit count.
3. Saves a snapshot, then flags a **sale** when either:
   - the deed transfer date falls within the last `LOOKBACK_DAYS` (default 90), or
   - the owner name differs from last week's snapshot.
4. Writes `data/events/sales_YYYY-MM-DD.csv`. Module 2 picks it up from there.

Properties with no unit count are **kept and flagged `units_unknown`**, not dropped.

It uses only the Python standard library. No API keys, no paid tools.

## What module 2 adds to each sale

- **Buyer portfolio:** how many Dallas County multifamily properties share the new owner's mailing address, and their total units. Three or more usually means a sponsor or fund (the "buyer type" score factor).
- **C/O name:** the "C/O ..." in the owner's mailing lines, often the sponsor or management company.
- **Texas franchise tax record** (free open data, `data.texas.gov` dataset `9cir-efmm`, updated quarterly): taxpayer number, Secretary of State file number, taxpayer address. Exact-name match only; misses say so in `notes`.
- **Officers and registered agent** from the Comptroller's public-data API, **only if** `COMPTROLLER_API_KEY` is set. The API documents an `x-api-key` header but not how to request a key: ask the Comptroller's office, and skip this until you have one.
- **Research links** you click yourself: DCAD account, county clerk search, Comptroller search, Google (property + management company, buyer, news), Maps, LinkedIn people search. Nothing scrapes LinkedIn or Google.

Output: `data/enriched/sales_enriched_YYYY-MM-DD.csv`. Lookups are cached in `data/cache/entities.json`.

## Run it on your computer first (optional, 5 minutes)

```bash
cd insurebot
python3 -m unittest discover -s tests     # 15 tests, no network needed
python3 main.py inspect                   # downloads DCAD, prints files + columns
python3 main.py backfill                  # last 90 days of sales -> data/events/ and data/enriched/
python3 main.py enrich                    # re-run enrichment only, no download
```

## Railway setup (a new, separate service, not the Sportarb one)

1. **Create the service.** Railway → your project (or a new project named Insurebot) → **New → Empty Service** named `insurebot`.
   Deploy the code with either method:
   - **Railway CLI:** `npm i -g @railway/cli`, `railway login`, `cd insurebot`, `railway link`, then `railway up`.
   - **GitHub:** push this folder to a private repo and connect it under **Settings → Source**.
2. **Add a volume.** Service → **Settings → Volumes → New Volume**, mount path `/data`.
   Snapshots live there. Without a volume, last week's snapshot is wiped on every run and only the deed-date rule works.
3. **Set variables** (Service → **Variables**), from `.env.example`:

   | Variable | Value | Needed in |
   | --- | --- | --- |
   | `DATA_DIR` | `/data` | Module 1 |
   | `DCAD_ZIP_URL` | Leave unset to use the default `DCAD2027_CURRENT.zip`. Update each January when DCAD renames the file | Module 1 |
   | `MIN_UNITS` | `50` | Module 1 |
   | `LOOKBACK_DAYS` | `90` | Module 1 |
   | `BACKFILL_DAYS` | `90` | Module 1 |
   | `MULTIFAMILY_SPTD_PREFIX` | `B` (confirm with `inspect`) | Module 1 |
   | `SOCRATA_APP_TOKEN` | Optional, free from data.texas.gov. Raises rate limits | Module 2 |
   | `COMPTROLLER_API_KEY` | Optional. Leave unset until you have one | Module 2 |
   | `ENRICH_ONLINE` | `1` (set `0` to skip web lookups) | Module 2 |
   | `TELEGRAM_BOT_TOKEN` | From BotFather. Paste it **only here in Railway**, never in chat or in code | Module 4 |
   | `TELEGRAM_CHAT_ID` | Your chat id | Module 4 |
   | `GOOGLE_SERVICE_ACCOUNT_JSON` | The service account key, pasted into Railway only | Module 5 |
   | `SHEET_ID` | The Insurebot Google Sheet id | Module 5 |

4. **First run = inspect.** Settings → **Deploy → Custom Start Command**: `python main.py inspect`.
   Deploy, open the **Deploy Logs**, and copy the section that starts `== Column matches` (no secrets in it) back to Claude.
   If a field shows no match, the column name lists in `dcad.py` get updated.
5. **Then backfill once.** Change the start command to `python main.py backfill`, deploy, and check the log for `N sales found`.
6. **Then schedule it.** Start command `python main.py scan`. Under **Settings → Cron Schedule** enter `0 12 * * 1`, which is Monday 12:00 UTC = 6:00 AM Central in winter (7:00 AM in summer). Set **Restart Policy** to *Never*, so a finished run doesn't restart in a loop.

Note: Railway's `railway.json` "config as code" is deprecated (supported until 2027-01-01), so this project sets everything in the dashboard instead.

## Files

```
insurebot/
  main.py               command line: inspect | scan | backfill | enrich
  insurebot/config.py   settings from environment variables
  insurebot/dcad.py     module 1
  insurebot/enrich.py   module 2
  tests/test_dcad.py    unit tests with a fake DCAD ZIP
  tests/test_enrich.py  module 2 tests with fake lookups
  .env.example          variable names (no values)
```
