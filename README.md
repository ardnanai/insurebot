# Insurebot

Lead engine for Beagle: finds US apartment purchases by large owners, scores
them, and alerts you on Telegram.

**Scope (since 2026-12-08): US apartment purchases where the deal is 1,000+ units, or the buyer owns 1,000+ units in total.**
The Dallas County pipeline below is kept but switched off by default.

| Module | File | Status |
| --- | --- | --- |
| 1. National deal-news collector | `insurebot/deals.py` | Built, 9 unit tests on fake feeds. Needs its first live run on Railway |
| 2. Enrichment (buyer, new manager, decision-maker links) | `insurebot/enrich.py` | Dallas version built; national version next |
| 3. Scoring | | |
| 4. Telegram alerts | `insurebot/telegram.py` | Built, 5 tests. Sends each qualifying deal plus a one-line run summary. Commands come later |
| 5. Google Sheet logging | | |
| Optional: Dallas County deed feed | `insurebot/dcad.py` | Built and run live. Off unless you run `scan` |

## Telegram setup (5 minutes)

1. In Railway → Variables, add `TELEGRAM_BOT_TOKEN` (from BotFather). Paste it only there, never in chat or code.
2. In Telegram, open your Insurebot bot and send it any message, like "hi".
3. In Railway, temporarily set the start command to `python main.py chatid` and deploy. The Deploy Logs print a line like `TELEGRAM_CHAT_ID=123456789`.
4. Add `TELEGRAM_CHAT_ID` with that number, set the start command back to `python main.py deals`, and deploy.

From then on, every run sends each qualifying deal at once. A one-line summary ("120 feed items checked, 0 qualify") comes once a day, on the run at `SUMMARY_HOUR_UTC` (default 14 = 8 AM Central in winter). Set `TELEGRAM_RUN_SUMMARY` to `always` for every run, or `off`.

## National deal collector (`python main.py deals`)

Sources, all free:

| Source | How | Notes |
| --- | --- | --- |
| Multifamily Dive | RSS | Feed verified |
| PR Newswire, Financial Services and General Business feeds | RSS | These carry the Real Estate and Real Estate Transactions releases; PR Newswire has no real-estate-only feed |
| REBusinessOnline | RSS | Feed verified. National deal news by region |
| MultifamilyBiz press releases | RSS | Feed verified. Multifamily-only press releases |
| Commercial Observer | RSS | Feed verified. NYC-heavy, but covers large portfolio trades |
| SEC filter | | An 8-K counts only if its item codes are deal items (1.01, 2.01, 7.01, 8.01) and a single sentence names apartments, a purchase or sale, and a unit count. This blocks homebuilder filings like Toll Brothers' backlog of homes |
| SEC EDGAR full-text search | 8-K filings, last 3 days | Runs only when `SEC_CONTACT_EMAIL` is set. The SEC requires a contact email in the request header; it isn't published |

What it stores: headline, link, date, and the units, price, buyer, seller and manager it pulls out of the feed text. It never fetches or saves article pages.

A deal **qualifies** when:

- `deal_1000`: the deal itself is 1,000+ units, or
- `buyer_1000`: the story says the buyer owns or manages 1,000+ units, or
- `known_buyer`: the buyer is in `data/deals/known_buyers.csv` with 1,000+ units, or
- `verify_price`: no unit count, but the price is $200M+ (check by hand; Low confidence).

To remove a buyer that was learned by mistake, run `python main.py forget "Buyer Name"` once as the start command (or set `FORGET_BUYERS` to names separated by `;` and run `python main.py forget`).

`known_buyers.csv` fills itself as big buyers show up, and you can add names by hand (name, units, source), for example from published top-owner rankings. The more names it holds, the more smaller deals by big owners get caught.

Output: `data/deals/new_deals_YYYY-MM-DD.csv` (this run) and `data/deals/all_deals.csv` (everything seen, so nothing is alerted twice).

Feeds only carry their latest items, so the collector can't backfill old deals: the log builds from the first run onward.

## Dallas County deed feed (optional, `scan` / `backfill`)

### What it does

1. Downloads DCAD's "Most Current Ownership" ZIP (free, public).
2. Keeps only multifamily accounts: state property code starting with `B`, or any account with a unit count.
3. Saves a snapshot, then flags a **sale** when either:
   - the deed transfer date falls within the last `LOOKBACK_DAYS` (default 90), or
   - the owner name differs from last week's snapshot.
4. Writes `data/events/sales_YYYY-MM-DD.csv`. Module 2 picks it up from there.

Properties with no unit count are **kept and flagged `units_unknown`**, not dropped.

It uses only the Python standard library. No API keys, no paid tools.

### What Dallas enrichment adds to each sale

- **Buyer portfolio:** how many Dallas County multifamily properties share the new owner's mailing address, and their total units. Three or more usually means a sponsor or fund (the "buyer type" score factor).
- **C/O name:** the "C/O ..." in the owner's mailing lines, often the sponsor or management company.
- **Texas franchise tax record** (free open data, `data.texas.gov` dataset `9cir-efmm`, updated quarterly): taxpayer number, Secretary of State file number, taxpayer address. Exact-name match only; misses say so in `notes`.
- **Officers and registered agent** from the Comptroller's public-data API, **only if** `COMPTROLLER_API_KEY` is set. The API documents an `x-api-key` header but not how to request a key: ask the Comptroller's office, and skip this until you have one.
- **Research links** you click yourself: DCAD account, county clerk search, Comptroller search, Google (property + management company, buyer, news), Maps, LinkedIn people search. Nothing scrapes LinkedIn or Google.

Output: `data/enriched/sales_enriched_YYYY-MM-DD.csv`. Lookups are cached in `data/cache/entities.json`.

## Run it on your computer first (optional, 5 minutes)

```bash
cd insurebot
python3 -m unittest discover -s tests     # 33 tests, no network needed
python3 main.py deals                     # national deal collector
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
   | `SEC_CONTACT_EMAIL` | An email the SEC can reach (yours or a Beagle ops address). Set it only in Railway | National collector |
   | `MIN_TOTAL_UNITS` | `1000` | National collector |
   | `MIN_PRICE_IF_NO_UNITS` | `200000000` | National collector |
   | `FEEDS` | Optional: comma-separated RSS URLs to replace the defaults | National collector |
   | `SOCRATA_APP_TOKEN` | Optional, free from data.texas.gov. Raises rate limits | Module 2 |
   | `COMPTROLLER_API_KEY` | Optional. Leave unset until you have one | Module 2 |
   | `ENRICH_ONLINE` | `1` (set `0` to skip web lookups) | Module 2 |
   | `TELEGRAM_BOT_TOKEN` | From BotFather. Paste it **only here in Railway**, never in chat or in code | Telegram |
   | `TELEGRAM_CHAT_ID` | Your chat id, from `python main.py chatid` | Telegram |
   | `TELEGRAM_RUN_SUMMARY` | `daily` (default), `always` or `off` | Telegram |
   | `SUMMARY_HOUR_UTC` | `14` | Telegram |
   | `GOOGLE_SERVICE_ACCOUNT_JSON` | The service account key, pasted into Railway only | Module 5 |
   | `SHEET_ID` | The Insurebot Google Sheet id | Module 5 |

4. **First run = inspect.** Settings → **Deploy → Custom Start Command**: `python main.py inspect`.
   Deploy, open the **Deploy Logs**, and copy the section that starts `== Column matches` (no secrets in it) back to Claude.
   If a field shows no match, the column name lists in `dcad.py` get updated.
5. **Then backfill once.** Change the start command to `python main.py backfill`, deploy, and check the log for `N sales found`.
6. **Schedule the national collector.** Start command `python main.py deals`. Under **Settings → Cron Schedule** enter `0 */2 * * *` (every 2 hours; Railway cron times are UTC). Busy feeds such as PR Newswire only show their latest items, so checking more often misses fewer deals. Set **Restart Policy** to *Never*, so a finished run doesn't restart in a loop.
   (The old Dallas weekly job was `python main.py scan` with `0 12 * * 1`. It's no longer scheduled.)

Note: Railway's `railway.json` "config as code" is deprecated (supported until 2027-01-01), so this project sets everything in the dashboard instead.

## Files

```
insurebot/
  main.py               command line: deals | forget | chatid | inspect | scan | backfill | enrich
  insurebot/config.py   settings from environment variables
  insurebot/deals.py    national deal-news collector
  insurebot/telegram.py Telegram alerts
  insurebot/dcad.py     Dallas County deed feed (optional)
  insurebot/enrich.py   Dallas enrichment
  tests/test_dcad.py    unit tests with a fake DCAD ZIP
  tests/test_enrich.py  enrichment tests with fake lookups
  tests/test_deals.py   deal collector tests with fake feeds and SEC results
  tests/test_telegram.py Telegram message tests with a fake sender
  .env.example          variable names (no values)
```
