"""National deal-news collector (new module 1).

Finds US apartment purchases where either the deal is 1,000+ units, or the
buyer owns 1,000+ units in total.

Sources (all free):
  - RSS feeds: trade press and press-release wires (FEEDS setting)
  - SEC EDGAR full-text search of recent 8-K filings (only if SEC_CONTACT_EMAIL
    is set, because the SEC requires a contact email in the User-Agent)

What is stored: headline, link, date and the fields pulled out of the text
(units, price, buyer, seller, manager). Article text is read in memory only
and never saved or republished. Article pages are never fetched: only what
the feed itself provides.

Output: DATA_DIR/deals/new_deals_YYYY-MM-DD.csv (this run's qualifying deals)
        DATA_DIR/deals/all_deals.csv           (running log, every run)
        DATA_DIR/deals/known_buyers.csv        (buyers with 1,000+ units; edit by hand too)
"""
from __future__ import annotations

import csv
import hashlib
import html
import json
import logging
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, asdict, fields
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable, Iterable

from . import config

log = logging.getLogger(__name__)

Fetch = Callable[[str, dict], bytes]  # (url, headers) -> raw body

EFTS_URL = "https://efts.sec.gov/LATEST/search-index"
SEC_QUERIES = ['"apartment communities" acquisition', '"multifamily" "acquisition" "units"']
# 8-K items that announce deals: 1.01 material agreement, 2.01 completed acquisition,
# 7.01 Reg FD (press releases), 8.01 other events. 2.02 (earnings) is excluded.
SEC_DEAL_ITEMS = {"1.01", "2.01", "7.01", "8.01"}


@dataclass
class Deal:
    deal_id: str
    source: str
    published: str
    title: str
    link: str
    units: int | None = None
    price_usd: int | None = None
    buyer: str = ""
    seller: str = ""
    manager: str = ""
    buyer_total_units: int | None = None
    qualifies: str = ""          # deal_1000 | buyer_1000 | known_buyer | verify_price | ""
    confidence: str = ""         # High | Medium | Low
    other_links: str = ""


DEAL_FIELDS = [f.name for f in fields(Deal)]

# ---------- text extraction ----------

NUM = r"(\d{1,3}(?:,\d{3})+|\d+)"
QUAL = r"(?:more than |over |nearly |approximately |about |roughly |almost |some )?"
UNIT_WORD = r"(?:-|\s)(?:unit|units|apartment units|apartment homes|apartments|homes|residences)\b"

BUYER_SIZE = re.compile(
    r"(?:owns?|own and operate|owns and operates|portfolio (?:of|totaling|totals|that includes|includes|now totals)"
    r"|manages?|oversees?)\s+" + QUAL + NUM + r"\s+(?:apartment |multifamily |residential )?(?:units|homes)",
    re.I)
DEAL_UNITS = re.compile(QUAL + NUM + UNIT_WORD, re.I)
PRICE = re.compile(r"\$\s?(\d+(?:\.\d+)?)\s*(billion|million|bn|mm|b|m)\b", re.I)
IS_DEAL = re.compile(r"\b(acquir\w*|acquisition|purchas\w*|buys|bought|sold|sells|sale of|closes|closed on|take[- ]private|to be acquired|merger)\b", re.I)
IS_MF = re.compile(r"\b(apartment|multifamily|multi-family|rental communit|residential communit|build-to-rent"
                   r"|student housing|\d[\d,]*[- ]units?)\b", re.I)
GENERIC_BUYER = re.compile(r"^(?:on |in |as |the company|we |our )|\bthe company\b", re.I)

BUYER_HEADLINE = re.compile(
    r"^(?P<b>.+?)\s+(?:has\s+)?(?:acquires|acquired|buys|bought|purchases|purchased|to acquire|agrees to acquire"
    r"|closes(?: on)?(?: the)? (?:acquisition|purchase) of|completes(?: the)? (?:acquisition|purchase) of"
    r"|announces(?: the)? (?:acquisition|purchase) of|expands .*? with)\b", re.I)
BUYER_TEXT = re.compile(
    r"(?P<b>[A-Z][\w&.,'\- ]{2,80}?)\s+(?:has\s+)?(?:acquired|purchased|bought|closed on the (?:acquisition|purchase) of"
    r"|completed the (?:acquisition|purchase) of|agreed to acquire)\b")
SELLER = re.compile(r"\bfrom\s+(?P<s>[A-Z][\w&.'\- ]{2,60}?)(?=\s+for\b|\s+in\b|[.,;(]|$)")
MANAGER = re.compile(
    r"(?:will be managed by|to be managed by|managed by|property management will be (?:handled|provided) by"
    r"|selected|tapped|named)\s+(?P<m>[A-Z][\w&.'\- ]{2,60}?)(?=\s+(?:as|to)\b|[.,;(]|$)")

_TAG = re.compile(r"<[^>]+>")


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(_TAG.sub(" ", text or ""))).strip()


def _num(s: str) -> int:
    return int(s.replace(",", ""))


SENTENCE = re.compile(r"(?<=[.;!?])\s+(?=[A-Z0-9\"(])")
# A unit count only counts when its own sentence says it's apartments. This stops
# homebuilder filings ("backlog of 11,292 homes") from looking like apartment deals.
MF_WORD = re.compile(r"\b(apartment|multifamily|multi-family|rental communit|residential communit"
                     r"|build-to-rent|student housing|senior housing|units?)\b", re.I)
APT_WORD = re.compile(r"\b(apartment|multifamily|multi-family|rental|build-to-rent|student housing)\b", re.I)
BAD_PARTY = re.compile(r"\b(unconsolidated|subsidiar|affiliates?|operations|the company|its|our|joint venture)\b", re.I)


def sentences(text: str) -> list[str]:
    return [x for x in SENTENCE.split(text or "") if x.strip()]


def extract(title: str, body: str, strict: bool = False) -> dict:
    """strict=True (SEC filings): unit counts and prices only from sentences that
    also say apartment/multifamily AND describe a purchase or sale."""
    text = f"{title}. {body}"
    sents = [title] + sentences(body)
    buyer_total = None
    for m in BUYER_SIZE.finditer(text):
        buyer_total = max(buyer_total or 0, _num(m.group(1)))
    units = None
    price = None
    for sent in sents:
        deal_sent = BUYER_SIZE.sub(" ", sent)
        apt = APT_WORD.search(sent) if strict else MF_WORD.search(sent)
        if not apt:
            continue
        if strict and not IS_DEAL.search(sent):
            continue
        for m in DEAL_UNITS.finditer(deal_sent):
            n = _num(m.group(1))
            if 2 <= n <= 200_000:  # ignore years, zip codes and the like
                units = max(units or 0, n)
        if IS_DEAL.search(sent) or sent is title:
            for m in PRICE.finditer(sent):
                mult = 1_000_000_000 if m.group(2).lower() in ("billion", "bn", "b") else 1_000_000
                price = max(price or 0, int(float(m.group(1)) * mult))
    buyer = ""
    m = BUYER_HEADLINE.search(title) or BUYER_TEXT.search(body or "")
    if m and not GENERIC_BUYER.search(m.group("b")):
        buyer = m.group("b").strip(" ,.")
    sm = SELLER.search(text)
    seller = sm.group("s").strip() if sm and not BAD_PARTY.search(sm.group("s")) else ""
    mgr = MANAGER.search(text)
    manager = mgr.group("m").strip() if mgr and not BAD_PARTY.search(mgr.group("m")) else ""
    return {
        "units": units, "price_usd": price, "buyer": buyer[:80], "seller": seller[:80], "manager": manager[:80],
        "buyer_total_units": buyer_total,
        "is_deal": bool(IS_DEAL.search(text)),
        "is_mf": bool(APT_WORD.search(text) if strict else IS_MF.search(text)),
    }


def norm_name(name: str) -> str:
    name = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower())
    name = re.sub(r"\b(llc|lp|inc|corp|corporation|co|company|the|group|partners|holdings|ltd)\b", " ", name)
    return re.sub(r"\s+", " ", name).strip()


# ---------- known buyers ----------

def load_known_buyers(path: Path) -> dict[str, int]:
    out: dict[str, int] = {}
    if path.exists():
        with open(path, newline="") as f:
            for row in csv.DictReader(f):
                key = norm_name(row.get("name", ""))
                if key:
                    out[key] = max(out.get(key, 0), int(row.get("units") or 0))
    return out


def save_known_buyers(path: Path, known: dict[str, int], names: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = {}
    if path.exists():
        with open(path, newline="") as f:
            existing = {norm_name(r["name"]): r for r in csv.DictReader(f)}
    for key, units in known.items():
        row = existing.get(key) or {"name": names.get(key, key), "units": 0, "source": "learned"}
        row["units"] = max(int(row.get("units") or 0), units)
        existing[key] = row
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["name", "units", "source"])
        w.writeheader()
        for row in sorted(existing.values(), key=lambda r: -int(r.get("units") or 0)):
            w.writerow({k: row.get(k, "") for k in ("name", "units", "source")})


def forget_buyer(path: Path, name: str) -> int:
    """Remove a wrongly learned buyer from known_buyers.csv. Returns rows removed."""
    if not path.exists():
        return 0
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    key = norm_name(name)
    keep = [r for r in rows if norm_name(r.get("name", "")) != key]
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["name", "units", "source"])
        w.writeheader()
        for r in keep:
            w.writerow({k: r.get(k, "") for k in ("name", "units", "source")})
    return len(rows) - len(keep)


def classify(d: Deal, known: dict[str, int]) -> None:
    """Set d.qualifies and d.confidence using the 1,000-unit rules."""
    floor = config.MIN_TOTAL_UNITS
    kb = known.get(norm_name(d.buyer), 0) if d.buyer else 0
    if d.units and d.units >= floor:
        d.qualifies = "deal_1000"
    elif d.buyer_total_units and d.buyer_total_units >= floor:
        d.qualifies = "buyer_1000"
    elif kb >= floor:
        d.qualifies = "known_buyer"
        d.buyer_total_units = d.buyer_total_units or kb
    elif d.units is None and d.price_usd and d.price_usd >= config.MIN_PRICE_IF_NO_UNITS:
        d.qualifies = "verify_price"
    else:
        d.qualifies = ""
    if not d.qualifies:
        d.confidence = ""
    elif d.qualifies == "verify_price" or not d.buyer:
        d.confidence = "Low"
    elif d.source.startswith("sec:") or d.units:
        d.confidence = "High" if d.units else "Medium"
    else:
        d.confidence = "Medium"


# ---------- sources ----------

def http_get(url: str, headers: dict) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT, **headers})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read(5_000_000)


def _date(s: str) -> str:
    s = (s or "").strip()
    if not s:
        return ""
    try:
        return parsedate_to_datetime(s).date().isoformat()
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return s[:10]


def parse_feed(raw: bytes) -> list[dict]:
    """RSS 2.0 or Atom -> [{title, link, body, published}]."""
    root = ET.fromstring(raw)
    items = []
    for it in root.iter():
        tag = it.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        def get(*names):
            for name in names:
                el = next((c for c in it if c.tag.split("}")[-1] == name), None)
                if el is not None:
                    return el
            return None
        title = clean((get("title").text if get("title") is not None else "") or "")
        link_el = get("link")
        link = ""
        if link_el is not None:
            link = (link_el.text or link_el.get("href") or "").strip()
        body_el = get("description", "summary", "encoded", "content")
        body = clean(body_el.text if body_el is not None else "")
        pub_el = get("pubDate", "published", "updated", "date")
        items.append({"title": title, "link": link, "body": body,
                      "published": _date(pub_el.text if pub_el is not None else "")})
    return items


def from_feeds(feeds: Iterable[str], fetch: Fetch, stats: dict | None = None) -> list[Deal]:
    stats = stats if stats is not None else {}
    deals = []
    for url in feeds:
        try:
            items = parse_feed(fetch(url, {}))
        except Exception as exc:
            log.warning("Feed failed %s: %s", url, exc)
            stats.setdefault("failed_feeds", []).append(url)
            continue
        stats["items"] = stats.get("items", 0) + len(items)
        host = urllib.parse.urlparse(url).netloc.replace("www.", "")
        for it in items:
            deals.extend(_to_deal(it, "rss:" + host))
    return deals


def from_sec(fetch: Fetch, today: date, days: int = 3, max_docs: int = 20) -> list[Deal]:
    if not config.SEC_CONTACT_EMAIL:
        log.info("SEC_CONTACT_EMAIL not set: skipping SEC EDGAR")
        return []
    ua = {"User-Agent": f"Insurebot {config.SEC_CONTACT_EMAIL}"}
    deals, seen, docs = [], set(), 0
    for q in SEC_QUERIES:
        params = {"q": q, "forms": "8-K", "startdt": (today - timedelta(days=days)).isoformat(),
                  "enddt": today.isoformat()}
        try:
            data = json.loads(fetch(EFTS_URL + "?" + urllib.parse.urlencode(params), ua))
        except Exception as exc:
            log.warning("SEC search failed: %s", exc)
            continue
        for hit in data.get("hits", {}).get("hits", []):
            if docs >= max_docs:
                break
            src = hit.get("_source", {})
            acc, _, fname = hit.get("_id", "").partition(":")
            ciks = src.get("ciks") or []
            if not (acc and fname and ciks) or hit["_id"] in seen:
                continue
            seen.add(hit["_id"])
            items = {str(i) for i in (src.get("items") or [])}
            if items and not items & SEC_DEAL_ITEMS:
                continue  # e.g. 2.02 earnings releases: not a purchase announcement
            link = f"https://www.sec.gov/Archives/edgar/data/{int(ciks[0])}/{acc.replace('-', '')}/{fname}"
            try:
                body = clean(fetch(link, ua).decode("utf-8", "ignore"))[:200_000]
                docs += 1
            except Exception as exc:
                log.warning("SEC filing fetch failed %s: %s", link, exc)
                continue
            filer = re.sub(r"\s*\(.*$", "", (src.get("display_names") or [""])[0])
            title = f"{filer} 8-K ({src.get('file_date', '')})"
            for d in _to_deal({"title": title, "link": link, "body": body,
                               "published": src.get("file_date", "")}, "sec:8-K", default_buyer=filer,
                              strict=True):
                deals.append(d)
    return deals


def _to_deal(item: dict, source: str, default_buyer: str = "", strict: bool = False) -> list[Deal]:
    x = extract(item["title"], item["body"], strict=strict)
    if not (x["is_deal"] and x["is_mf"]):
        return []
    if strict and not x["units"]:
        return []  # SEC filings must state an apartment unit count in a deal sentence
    did = hashlib.sha1((item["link"] or item["title"]).encode()).hexdigest()[:12]
    return [Deal(deal_id=did, source=source, published=item.get("published", ""), title=item["title"][:200],
                 link=item["link"], units=x["units"], price_usd=x["price_usd"],
                 buyer=default_buyer or x["buyer"], seller=x["seller"], manager=x["manager"],
                 buyer_total_units=x["buyer_total_units"])]


# ---------- dedupe, persist ----------

def _same_deal(a: Deal, b: Deal) -> bool:
    if a.link and a.link == b.link:
        return True
    if a.buyer and norm_name(a.buyer) == norm_name(b.buyer) and a.units and a.units == b.units:
        return True
    return False


def dedupe(new: list[Deal], history: list[Deal]) -> list[Deal]:
    out: list[Deal] = []
    for d in new:
        if any(_same_deal(d, h) for h in history):
            continue
        twin = next((o for o in out if _same_deal(d, o)), None)
        if twin:
            if d.link and d.link != twin.link and d.link not in twin.other_links:
                twin.other_links = "|".join(x for x in (twin.other_links, d.link) if x)
            continue
        out.append(d)
    return out


def load_history(path: Path) -> list[Deal]:
    if not path.exists():
        return []
    out = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            for k in ("units", "price_usd", "buyer_total_units"):
                row[k] = int(row[k]) if row.get(k) else None
            out.append(Deal(**{k: row.get(k, "") for k in DEAL_FIELDS}))
    return out


def append_csv(path: Path, deals: list[Deal]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new_file = not path.exists()
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=DEAL_FIELDS)
        if new_file:
            w.writeheader()
        for d in deals:
            w.writerow(asdict(d))


def run(today: date, fetch: Fetch = http_get, data_dir: Path | None = None) -> tuple[list[Deal], Path, dict]:
    """Returns (qualifying deals, output file, stats). stats: items, deal_like,
    new, qualifying, failed_feeds, sec_on."""
    base = (data_dir or config.DATA_DIR) / "deals"
    known_path = base / "known_buyers.csv"
    known = load_known_buyers(known_path)
    history = load_history(base / "all_deals.csv")

    stats: dict = {"items": 0, "failed_feeds": [], "sec_on": bool(config.SEC_CONTACT_EMAIL)}
    found = from_feeds(config.FEEDS, fetch, stats) + from_sec(fetch, today)
    fresh = dedupe(found, history)
    learned, names = {}, {}
    for d in fresh:
        classify(d, known)
        size = max(d.buyer_total_units or 0, d.units or 0)
        if d.buyer and size >= config.MIN_TOTAL_UNITS:
            k = norm_name(d.buyer)
            learned[k], names[k] = max(learned.get(k, 0), size), d.buyer
    if learned:
        save_known_buyers(known_path, learned, names)

    append_csv(base / "all_deals.csv", fresh)
    qualifying = [d for d in fresh if d.qualifies]
    out = base / f"new_deals_{today.isoformat()}.csv"
    if out.exists():
        out.unlink()
    append_csv(out, qualifying)
    stats.update(deal_like=len(found), new=len(fresh), qualifying=len(qualifying))
    log.info("%d feed items, %d looked like apartment deals, %d new, %d qualify",
             stats["items"], len(found), len(fresh), len(qualifying))
    return qualifying, out, stats
