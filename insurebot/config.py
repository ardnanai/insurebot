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
