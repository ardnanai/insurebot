"""Settings read from environment variables (set them in Railway > Variables).

Module 1 needs no secrets. TELEGRAM_BOT_TOKEN and the Google service account
come in later modules; never commit them or paste them in chat.
"""
import os
from pathlib import Path

# The "Most Current Ownership" file on DCAD's Data Products page.
# DCAD renames it each year (DCAD2027_CURRENT.zip, DCAD2028_CURRENT.zip, ...),
# so it is a variable, not hard-coded logic.
DEFAULT_DCAD_ZIP_URL = (
    "https://dallascad.org/ViewPDFs.aspx?type=3&id="
    "%5C%5CDCAD.ORG%5CWEB%5CWEBDATA%5CWEBFORMS%5Cdata%20products%5CDCAD2027_CURRENT.zip"
)


def _int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    return int(raw) if raw else default


DATA_DIR = Path(os.getenv("DATA_DIR", "./data"))
DCAD_ZIP_URL = os.getenv("DCAD_ZIP_URL", DEFAULT_DCAD_ZIP_URL)
MIN_UNITS = _int("MIN_UNITS", 50)
LOOKBACK_DAYS = _int("LOOKBACK_DAYS", 90)
# State property tax (SPTD) codes that start with this prefix are multifamily.
# Texas category B = multifamily residence. Confirm with `python main.py inspect`.
MULTIFAMILY_SPTD_PREFIX = os.getenv("MULTIFAMILY_SPTD_PREFIX", "B").upper()
USER_AGENT = "Insurebot/0.1 (public-records lead research)"

# Module 2 (enrichment). Both optional.
# SOCRATA_APP_TOKEN: free token from data.texas.gov; raises rate limits, works without it.
SOCRATA_APP_TOKEN = os.getenv("SOCRATA_APP_TOKEN", "").strip()
# COMPTROLLER_API_KEY: key for api.comptroller.texas.gov public data (officers,
# registered agent). Leave unset until you have one; enrichment skips that step.
COMPTROLLER_API_KEY = os.getenv("COMPTROLLER_API_KEY", "").strip()
# Set ENRICH_ONLINE=0 to skip all web lookups (portfolio + links still work).
ENRICH_ONLINE = os.getenv("ENRICH_ONLINE", "1").strip() != "0"

# National deal-news collector (new module 1)
MIN_TOTAL_UNITS = _int("MIN_TOTAL_UNITS", 1000)          # deal size OR buyer's total units
MIN_PRICE_IF_NO_UNITS = _int("MIN_PRICE_IF_NO_UNITS", 200_000_000)  # flag big-dollar deals with no unit count
DEFAULT_FEEDS = [
    "https://www.multifamilydive.com/feeds/news/",                                            # verified RSS 2.0
    "https://www.prnewswire.com/rss/financial-services-latest-news/financial-services-latest-news-list.rss",  # includes Real Estate
    "https://www.prnewswire.com/rss/general-business-latest-news/general-business-latest-news-list.rss",      # includes RE Transactions
    "https://rebusinessonline.com/feed/",                                                     # verified RSS 2.0
    "https://www.multifamilybiz.com/rss?s=PR",                                                # verified RSS 2.0, multifamily press releases
    "https://commercialobserver.com/feed/",                                                   # verified RSS 2.0
]
# Multi-Housing News (/feed/) was dropped on 2026-12-09: it refuses automated requests.
FEEDS = [u.strip() for u in os.getenv("FEEDS", "").split(",") if u.strip()] or DEFAULT_FEEDS
# The SEC requires a contact email in the User-Agent. Unset = SEC search is skipped.
SEC_CONTACT_EMAIL = os.getenv("SEC_CONTACT_EMAIL", "").strip()
# Dallas County DCAD pipeline: off by default since the national pivot.
DCAD_ENABLED = os.getenv("DCAD_ENABLED", "0").strip() == "1"

# Telegram (set only in Railway > Variables)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
# Run summary: "daily" (default: only on the run in SUMMARY_HOUR_UTC, or when deals are found),
# "always" (every run), or "off". Old values 1/0 mean always/off.
_summary = os.getenv("TELEGRAM_RUN_SUMMARY", "daily").strip().lower()
TELEGRAM_RUN_SUMMARY = {"1": "always", "0": "off"}.get(_summary, _summary)
SUMMARY_HOUR_UTC = _int("SUMMARY_HOUR_UTC", 14)  # 14:00 UTC = 8 AM Central in winter
