"""Module 2: enrich each sale with who bought it and where to look next.

For each sale event from module 1 it adds:
  - buyer portfolio: how many other Dallas County multifamily properties share
    the new owner's mailing address (a sponsor/fund signal), and their units
  - care_of: the "C/O ..." name in the owner's mailing lines, which is often
    the sponsor or the management company
  - Texas franchise tax record (free open data, data.texas.gov dataset 9cir-efmm):
    taxpayer number, SOS file number, taxpayer mailing address
  - officers and registered agent from the Comptroller public-data API,
    ONLY if COMPTROLLER_API_KEY is set (optional; see README)
  - one-click research links: DCAD, county clerk, Comptroller, Google, Maps, LinkedIn

Lookups are cached in DATA_DIR/cache/entities.json so a weekly run makes only
a handful of web calls. Nothing here scrapes LinkedIn or any site whose terms
forbid it: LinkedIn and Google are links you click yourself.
"""
from __future__ import annotations

import csv
import json
import logging
import re
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, asdict, field
from datetime import date
from pathlib import Path
from typing import Callable

from . import config, dcad

log = logging.getLogger(__name__)

SOCRATA_URL = "https://data.texas.gov/resource/9cir-efmm.json"
COMPTROLLER_URL = "https://api.comptroller.texas.gov/public-data/v1/public/franchise-tax/{id}"
CLERK_SEARCH_URL = "https://dallascounty.org/services/record-search/"
COMPTROLLER_SEARCH_URL = "https://comptroller.texas.gov/taxes/franchise/account-status/search"

Fetch = Callable[[str, dict], object]  # (url, headers) -> parsed JSON


@dataclass
class Enriched:
    account: str
    portfolio_props: int = 0
    portfolio_units: int = 0
    portfolio_accounts: str = ""
    care_of: str = ""
    taxpayer_number: str = ""
    sos_file_number: str = ""
    taxpayer_address: str = ""
    registered_agent: str = ""
    officers: str = ""
    links: dict = field(default_factory=dict)
    notes: str = ""


# ---------- offline enrichment (no network) ----------

def mailing_key(mailing: str) -> str:
    """First street line + 5-digit zip, normalized. '' if not enough to match on."""
    parts = [p.strip() for p in (mailing or "").split(",") if p.strip()]
    if not parts:
        return ""
    street = next((p for p in parts if re.match(r"^\d", p) or p.upper().startswith(("PO BOX", "P O BOX"))), "")
    zip5 = next((p[:5] for p in reversed(parts) if re.fullmatch(r"\d{5}(-?\d{4})?", p)), "")
    if not street or not zip5:
        return ""
    return f"{dcad.normalize_owner(street)}|{zip5}"


def portfolio_index(props: dict[str, dcad.Property]) -> dict[str, list[dcad.Property]]:
    idx: dict[str, list[dcad.Property]] = defaultdict(list)
    for p in props.values():
        k = mailing_key(p.owner_mailing)
        if k:
            idx[k].append(p)
    return idx


_CO = re.compile(r"\b(?:C/O|C\\O|CARE OF|ATTN:?)\s+(.+)", re.I)


def care_of(*fields: str) -> str:
    for f in fields:
        for part in (f or "").split(","):
            m = _CO.search(part)
            if m:
                return m.group(1).strip(" .")
    return ""


def research_links(e: dcad.SaleEvent) -> dict[str, str]:
    q = urllib.parse.quote_plus
    place = " ".join(x for x in (e.prop_name, e.address, e.city or "Dallas", "TX", e.zip) if x)
    who = e.owner
    return {
        "dcad": dcad.dcad_account_url(e.account),
        "clerk_deed_search": CLERK_SEARCH_URL,
        "comptroller_search": COMPTROLLER_SEARCH_URL,
        "google_property": "https://www.google.com/search?q=" + q(f"{place} apartments management company"),
        "google_buyer": "https://www.google.com/search?q=" + q(f'"{who}" multifamily Dallas'),
        "news": "https://www.google.com/search?tbm=nws&q=" + q(f"{e.prop_name or e.address} Dallas apartments sold"),
        "maps": "https://www.google.com/maps/search/?api=1&query=" + q(place),
        "linkedin_people": "https://www.linkedin.com/search/results/people/?keywords="
                           + q(f"{care_of(e.owner2, e.owner_mailing) or who} asset manager"),
    }


# ---------- online lookups (cached) ----------

def http_json(url: str, headers: dict) -> object:
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT, **headers})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


class Cache:
    def __init__(self, path: Path):
        self.path = path
        self.data = json.loads(path.read_text()) if path.exists() else {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value):
        self.data[key] = value

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=1, sort_keys=True))


def franchise_record(name: str, fetch: Fetch, cache: Cache) -> dict:
    """Exact-name lookup in the Comptroller's open franchise-tax dataset."""
    key = "ft:" + dcad.normalize_owner(name)
    hit = cache.get(key)
    if hit is not None:
        return hit
    clean = re.sub(r"\s+", " ", name.upper()).strip().replace("'", "''")
    params = {"$where": f"upper(taxpayer_name)='{clean}'", "$limit": "5"}
    headers = {"X-App-Token": config.SOCRATA_APP_TOKEN} if config.SOCRATA_APP_TOKEN else {}
    try:
        rows = fetch(SOCRATA_URL + "?" + urllib.parse.urlencode(params), headers) or []
    except Exception as exc:  # network trouble must not stop the weekly run
        log.warning("Franchise tax lookup failed for %r: %s", name, exc)
        return {}
    rec = rows[0] if rows else {}
    cache.set(key, rec)
    return rec


def _find(obj, key):
    """Find the first value for `key` anywhere in nested JSON."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = _find(v, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find(v, key)
            if r is not None:
                return r
    return None


def officers_and_agent(taxpayer_number: str, fetch: Fetch, cache: Cache) -> tuple[str, str]:
    if not (config.COMPTROLLER_API_KEY and re.fullmatch(r"\d{11}", taxpayer_number or "")):
        return "", ""
    key = "officers:" + taxpayer_number
    hit = cache.get(key)
    if hit is None:
        try:
            hit = fetch(COMPTROLLER_URL.format(id=taxpayer_number), {"x-api-key": config.COMPTROLLER_API_KEY})
        except Exception as exc:
            log.warning("Comptroller API failed for %s: %s", taxpayer_number, exc)
            return "", ""
        cache.set(key, hit)
    agent = _find(hit, "registeredAgentName") or ""
    people = _find(hit, "officerInfo") or []
    officers = "; ".join(
        " ".join(x for x in (str(o.get("name", "")).strip(), f"({o.get('title')})" if o.get("title") else "") if x)
        for o in people if isinstance(o, dict) and o.get("name")
    )
    return officers, agent


# ---------- pipeline ----------

def enrich_events(
    events: list[dcad.SaleEvent],
    props: dict[str, dcad.Property],
    fetch: Fetch | None = http_json,
    cache: Cache | None = None,
) -> list[Enriched]:
    """fetch=None runs offline (portfolio, care-of and links only)."""
    cache = cache or Cache(config.DATA_DIR / "cache" / "entities.json")
    idx = portfolio_index(props)
    out = []
    for e in events:
        r = Enriched(account=e.account, links=research_links(e))
        group = idx.get(mailing_key(e.owner_mailing), [])
        others = [p for p in group if p.account != e.account]
        r.portfolio_props = len(group) if group else 1
        r.portfolio_units = sum(p.units or 0 for p in group) if group else (e.units or 0)
        r.portfolio_accounts = "|".join(p.account for p in others[:20])
        r.care_of = care_of(e.owner2, e.owner_mailing)
        if fetch is not None and e.owner:
            ft = franchise_record(e.owner, fetch, cache)
            r.taxpayer_number = ft.get("taxpayer_number", "")
            r.sos_file_number = ft.get("secretary_of_state_sos_or_coa_file_number", "")
            r.taxpayer_address = ", ".join(x for x in (ft.get("taxpayer_address"), ft.get("taxpayer_city"),
                                                     ft.get("taxpayer_state"), ft.get("taxpayer_zip")) if x)
            if not ft:
                r.notes = "no exact franchise-tax match; try the Comptroller search link"
            r.officers, r.registered_agent = officers_and_agent(r.taxpayer_number, fetch, cache)
        out.append(r)
    cache.save()
    return out


def write_enriched(events: list[dcad.SaleEvent], enriched: list[Enriched], on: date,
                   data_dir: Path | None = None) -> Path:
    d = (data_dir or config.DATA_DIR) / "enriched"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"sales_enriched_{on.isoformat()}.csv"
    by_acct = {r.account: r for r in enriched}
    link_keys = list(research_links(events[0]).keys()) if events else []
    extra = [f for f in Enriched.__dataclass_fields__ if f not in ("account", "links")]
    fields = dcad.SNAPSHOT_FIELDS + ["reasons", "previous_owner", "detected_on"] + extra + \
        [f"link_{k}" for k in link_keys]
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for e in events:
            r = by_acct[e.account]
            row = asdict(e)
            row["reasons"] = "|".join(e.reasons)
            row.update({k: v for k, v in asdict(r).items() if k in extra})
            row.update({f"link_{k}": v for k, v in r.links.items()})
            w.writerow(row)
    return path


def load_events(path: Path) -> list[dcad.SaleEvent]:
    out = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            row["units"] = int(row["units"]) if row.get("units") else None
            row["reasons"] = [x for x in row.get("reasons", "").split("|") if x]
            out.append(dcad.SaleEvent(**row))
    return out
