"""Module 1: download the DCAD ownership file and find multifamily sales.

Flow:
  download_zip()          -> data/raw/dcad_current.zip
  load_multifamily()      -> one row per multifamily account (owner, deed date, units)
  find_sales()            -> accounts whose deed date is recent OR whose owner
                             changed since last week's snapshot
  save_snapshot()         -> data/snapshots/multifamily_YYYY-MM-DD.csv
  write_events()          -> data/events/sales_YYYY-MM-DD.csv (input for module 2)

DCAD's exact column names are not documented on its website; they are in the
reference docs inside the ZIP. So every column is looked up from a list of
likely names (COLUMN_CANDIDATES). Run `python main.py inspect` once to print
the real headers, and add any name that doesn't match to the lists below.
"""
from __future__ import annotations

import csv
import io
import logging
import re
import shutil
import urllib.request
import zipfile
from collections import Counter
from dataclasses import dataclass, field, asdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Iterator

from . import config

log = logging.getLogger(__name__)

csv.field_size_limit(10_000_000)

# Which file inside the ZIP holds what. Matched case-insensitively by substring.
FILE_HINTS = {
    "account": "ACCOUNT_INFO",
    "appraisal": "ACCOUNT_APPRL_YEAR",
    "commercial": "COM_DETAIL",
}

# Likely column names, first match wins. Extend after running `inspect`.
COLUMN_CANDIDATES = {
    "account": ["ACCOUNT_NUM", "ACCOUNT_NUMBER", "ACCT", "ACCOUNT"],
    "owner": ["OWNER_NAME1", "OWNER_NAME", "OWNER1", "OWNER"],
    "owner2": ["OWNER_NAME2", "OWNER2"],
    "owner_addr1": ["OWNER_ADDRESS_LINE1", "OWNER_ADDRESS"],
    "owner_addr2": ["OWNER_ADDRESS_LINE2"],
    "owner_addr3": ["OWNER_ADDRESS_LINE3"],
    "owner_addr4": ["OWNER_ADDRESS_LINE4"],
    "owner_city": ["OWNER_CITY"],
    "owner_state": ["OWNER_STATE"],
    "owner_zip": ["OWNER_ZIPCODE", "OWNER_ZIP"],
    "deed_date": ["DEED_TXFR_DATE", "DEED_TRANSFER_DATE", "DEED_DATE"],
    "street_num": ["STREET_NUM", "SITUS_NUM"],
    "street_name": ["FULL_STREET_NAME", "STREET_NAME", "SITUS_STREET"],
    "address": ["PROPERTY_ADDRESS", "SITUS_ADDRESS"],
    "city": ["PROPERTY_CITY", "SITUS_CITY"],
    "zip": ["PROPERTY_ZIPCODE", "SITUS_ZIP", "ZIPCODE"],
    "sptd": ["SPTD_CODE", "SPTD_CD", "STATE_CD", "STATE_CODE"],
    "units": ["NUM_UNITS", "UNITS", "UNIT_CNT", "NUM_OF_UNITS"],
    "prop_name": ["PROPERTY_NAME", "BLDG_NAME", "PROP_NAME"],
    "bldg_class": ["BLDG_CLASS_DESC", "BLDG_CLASS_CD", "PROPERTY_QUAL_DESC"],
}

DATE_FORMATS = ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%Y %H:%M:%S", "%d-%b-%y", "%d-%b-%Y", "%Y%m%d")


@dataclass
class Property:
    account: str
    owner: str = ""
    owner2: str = ""
    owner_mailing: str = ""
    deed_date: str = ""  # ISO yyyy-mm-dd or ""
    address: str = ""
    city: str = ""
    zip: str = ""
    sptd: str = ""
    units: int | None = None
    prop_name: str = ""
    bldg_class: str = ""


@dataclass
class SaleEvent(Property):
    reasons: list[str] = field(default_factory=list)
    previous_owner: str = ""
    detected_on: str = ""


# ---------- download ----------

def download_zip(url: str = config.DCAD_ZIP_URL, dest_dir: Path | None = None) -> Path:
    dest_dir = dest_dir or config.DATA_DIR / "raw"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / "dcad_current.zip"
    tmp = dest.with_suffix(".part")
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT})
    log.info("Downloading %s", url)
    with urllib.request.urlopen(req, timeout=600) as resp, open(tmp, "wb") as out:
        shutil.copyfileobj(resp, out, length=1024 * 1024)
    if not zipfile.is_zipfile(tmp):
        raise RuntimeError(
            "DCAD returned something that is not a ZIP. The file name may have changed "
            "for the new year: check DCAD's Data Products page and update DCAD_ZIP_URL."
        )
    tmp.replace(dest)
    log.info("Saved %s (%.1f MB)", dest, dest.stat().st_size / 1e6)
    return dest


# ---------- reading the ZIP ----------

def _find_member(zf: zipfile.ZipFile, hint: str) -> str | None:
    for name in zf.namelist():
        if hint.upper() in Path(name).name.upper() and name.upper().endswith((".CSV", ".TXT")):
            return name
    return None


def _rows(zf: zipfile.ZipFile, member: str) -> Iterator[dict[str, str]]:
    with zf.open(member) as raw:
        text = io.TextIOWrapper(raw, encoding="latin-1", newline="")
        reader = csv.DictReader(text)
        reader.fieldnames = [h.strip().upper() for h in (reader.fieldnames or [])]
        for row in reader:
            yield {k: (v or "").strip() for k, v in row.items() if k}


def _resolve(headers: Iterable[str], key: str) -> str | None:
    hs = {h.upper() for h in headers}
    for cand in COLUMN_CANDIDATES[key]:
        if cand in hs:
            return cand
    return None


def _headers(zf: zipfile.ZipFile, member: str) -> list[str]:
    with zf.open(member) as raw:
        first = io.TextIOWrapper(raw, encoding="latin-1", newline="").readline()
    return [h.strip().upper() for h in next(csv.reader([first]))]


def parse_date(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    log.debug("Unparsed date %r", value)
    return ""


def _to_int(value: str) -> int | None:
    value = re.sub(r"[^\d.]", "", value or "")
    if not value:
        return None
    try:
        return int(float(value))
    except ValueError:
        return None


def normalize_owner(name: str) -> str:
    """Compare owners loosely: 'ABC Apartments, LLC' == 'ABC APARTMENTS LLC'."""
    name = re.sub(r"[^A-Z0-9 ]", " ", (name or "").upper())
    return re.sub(r"\s+", " ", name).strip()


def inspect_zip(zip_path: Path, sample_rows: int = 3) -> str:
    """Human-readable list of files, headers and sample rows. Run once on Railway."""
    out = []
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            out.append(f"\n== {info.filename} ({info.file_size / 1e6:.1f} MB)")
            if not info.filename.upper().endswith((".CSV", ".TXT")):
                continue
            out.append("columns: " + ", ".join(_headers(zf, info.filename)))
            for i, row in enumerate(_rows(zf, info.filename)):
                if i >= sample_rows:
                    break
                out.append("  " + str(row))
        out.append("\n== Column matches")
        for kind, hint in FILE_HINTS.items():
            member = _find_member(zf, hint)
            if not member:
                out.append(f"{kind}: NO FILE matching '{hint}'")
                continue
            hs = _headers(zf, member)
            for key in COLUMN_CANDIDATES:
                col = _resolve(hs, key)
                if col:
                    out.append(f"{kind}.{key} -> {member}:{col}")
    return "\n".join(out)


def load_multifamily(zip_path: Path) -> dict[str, Property]:
    """Return multifamily accounts keyed by account number.

    Multifamily = SPTD code starting with MULTIFAMILY_SPTD_PREFIX, or any account
    with a unit count in the commercial detail file. Units are summed across
    buildings on the account.
    """
    props: dict[str, Property] = {}
    with zipfile.ZipFile(zip_path) as zf:
        acct_m = _find_member(zf, FILE_HINTS["account"])
        appr_m = _find_member(zf, FILE_HINTS["appraisal"])
        com_m = _find_member(zf, FILE_HINTS["commercial"])
        if not acct_m:
            raise RuntimeError("No ACCOUNT_INFO file in the ZIP. Run `inspect` and update FILE_HINTS.")

        # 1) Which accounts are multifamily (SPTD code) and their units.
        sptd: dict[str, str] = {}
        source = appr_m or acct_m
        hs = _headers(zf, source)
        a_col, s_col = _resolve(hs, "account"), _resolve(hs, "sptd")
        if s_col:
            for row in _rows(zf, source):
                code = row.get(s_col, "").upper()
                if code.startswith(config.MULTIFAMILY_SPTD_PREFIX):
                    sptd[row[a_col]] = code
            top = Counter(sptd.values()).most_common(10)
            log.info("Multifamily SPTD codes kept (prefix %r): %s", config.MULTIFAMILY_SPTD_PREFIX, top)
            if not sptd:
                log.warning("No SPTD code starts with %r: run `inspect` and set MULTIFAMILY_SPTD_PREFIX",
                            config.MULTIFAMILY_SPTD_PREFIX)
        else:
            log.warning("No SPTD column found in %s; relying on unit counts only", source)

        units: dict[str, int] = {}
        names: dict[str, str] = {}
        classes: dict[str, str] = {}
        if com_m:
            hs = _headers(zf, com_m)
            a_col = _resolve(hs, "account")
            u_col, n_col, c_col = _resolve(hs, "units"), _resolve(hs, "prop_name"), _resolve(hs, "bldg_class")
            for row in _rows(zf, com_m):
                acct = row[a_col]
                if sptd and acct not in sptd:
                    continue
                if u_col:
                    n = _to_int(row.get(u_col, ""))
                    if n:
                        units[acct] = units.get(acct, 0) + n
                if n_col and row.get(n_col) and acct not in names:
                    names[acct] = row[n_col]
                if c_col and row.get(c_col) and acct not in classes:
                    classes[acct] = row[c_col]
        else:
            log.warning("No COM_DETAIL file; unit counts unavailable")

        wanted = set(sptd) | set(units)

        # 2) Owner, deed date and address for those accounts.
        hs = _headers(zf, acct_m)
        col = {k: _resolve(hs, k) for k in COLUMN_CANDIDATES}
        if not col["owner"] or not col["deed_date"]:
            log.warning("Owner or deed-date column not found in %s: %s", acct_m, col)
        for row in _rows(zf, acct_m):
            acct = row.get(col["account"], "")
            if acct not in wanted:
                continue
            g = lambda k: row.get(col[k], "") if col[k] else ""
            address = g("address") or " ".join(x for x in (g("street_num"), g("street_name")) if x)
            mailing = ", ".join(x for x in (g("owner_addr1"), g("owner_addr2"), g("owner_addr3"), g("owner_addr4"),
                                            g("owner_city"), g("owner_state"), g("owner_zip")[:5]) if x)
            props[acct] = Property(
                account=acct,
                owner=g("owner"),
                owner2=g("owner2"),
                owner_mailing=mailing,
                deed_date=parse_date(g("deed_date")),
                address=address,
                city=g("city"),
                zip=g("zip")[:5],
                sptd=sptd.get(acct, ""),
                units=units.get(acct),
                prop_name=names.get(acct, ""),
                bldg_class=classes.get(acct, ""),
            )
    log.info("Loaded %d multifamily accounts", len(props))
    return props


# ---------- snapshots and diff ----------

SNAPSHOT_FIELDS = [f for f in Property.__dataclass_fields__]


def save_snapshot(props: dict[str, Property], on: date, data_dir: Path | None = None) -> Path:
    d = (data_dir or config.DATA_DIR) / "snapshots"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"multifamily_{on.isoformat()}.csv"
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SNAPSHOT_FIELDS)
        w.writeheader()
        for p in props.values():
            w.writerow(asdict(p))
    return path


def latest_snapshot(before: date, data_dir: Path | None = None) -> Path | None:
    d = (data_dir or config.DATA_DIR) / "snapshots"
    if not d.exists():
        return None
    older = sorted(p for p in d.glob("multifamily_*.csv") if p.stem.split("_")[-1] < before.isoformat())
    return older[-1] if older else None


def load_snapshot(path: Path) -> dict[str, Property]:
    out = {}
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            row["units"] = int(row["units"]) if row.get("units") else None
            out[row["account"]] = Property(**row)
    return out


def find_sales(
    current: dict[str, Property],
    previous: dict[str, Property] | None,
    today: date,
    lookback_days: int = config.LOOKBACK_DAYS,
    min_units: int = config.MIN_UNITS,
) -> list[SaleEvent]:
    """A sale is: deed date within the lookback window, or a new owner name
    compared with last snapshot. Properties with unknown units are kept and
    flagged, because dropping them silently would hide real sales."""
    cutoff = today - timedelta(days=lookback_days)
    events = []
    for acct, p in current.items():
        if p.units is not None and p.units < min_units:
            continue
        reasons = []
        prev_owner = ""
        if p.deed_date and cutoff.isoformat() <= p.deed_date <= today.isoformat():
            reasons.append("recent_deed")
        if previous is not None and acct in previous:
            old = previous[acct]
            if normalize_owner(old.owner) and normalize_owner(old.owner) != normalize_owner(p.owner):
                reasons.append("owner_changed")
                prev_owner = old.owner
        if not reasons:
            continue
        if p.units is None:
            reasons.append("units_unknown")
        events.append(SaleEvent(**asdict(p), reasons=reasons, previous_owner=prev_owner,
                                detected_on=today.isoformat()))
    events.sort(key=lambda e: (e.deed_date or "", e.units or 0), reverse=True)
    return events


def write_events(events: list[SaleEvent], on: date, data_dir: Path | None = None) -> Path:
    d = (data_dir or config.DATA_DIR) / "events"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"sales_{on.isoformat()}.csv"
    fields = SNAPSHOT_FIELDS + ["reasons", "previous_owner", "detected_on"]
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for e in events:
            row = asdict(e)
            row["reasons"] = "|".join(e.reasons)
            w.writerow(row)
    return path


def dcad_account_url(account: str) -> str:
    """Evidence link for alerts: the account's public DCAD page.
    URL pattern not yet verified: open one link by hand before trusting it."""
    return f"https://www.dallascad.org/AcctDetailCom.aspx?ID={account}"
