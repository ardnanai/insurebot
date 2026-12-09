"""Telegram alerts (send-only for now; commands come with the Sheet module).

Needs two Railway variables:
  TELEGRAM_BOT_TOKEN  from BotFather (Railway only, never in chat or code)
  TELEGRAM_CHAT_ID    your chat id: message the bot once, then run
                      `python main.py chatid` and read it from the Deploy Logs
"""
from __future__ import annotations

import html
import json
import logging
import urllib.parse
import urllib.request

from . import config

log = logging.getLogger(__name__)

API = "https://api.telegram.org/bot{token}/{method}"

BADGE = {
    "deal_1000": ("🎯", "BIG DEAL"),
    "buyer_1000": ("🏢", "BIG BUYER"),
    "known_buyer": ("🏢", "KNOWN BIG BUYER"),
    "verify_price": ("⚠️", "VERIFY"),
}
WHY = {
    "deal_1000": "the deal itself is {units} units",
    "buyer_1000": "the buyer owns about {total} units",
    "known_buyer": "the buyer is on your big-buyer list ({total} units)",
    "verify_price": "${price}M with no unit count given: check the units before outreach",
}


def _call(method: str, payload: dict, token: str | None = None) -> dict:
    token = token or config.TELEGRAM_BOT_TOKEN
    data = urllib.parse.urlencode(payload).encode()
    req = urllib.request.Request(API.format(token=token, method=method), data=data)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode())


def enabled() -> bool:
    return bool(config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID)


def send(text: str, sender=_call) -> bool:
    if not enabled():
        log.info("Telegram not configured; message not sent")
        return False
    try:
        sender("sendMessage", {"chat_id": config.TELEGRAM_CHAT_ID, "text": text[:4000],
                               "parse_mode": "HTML", "disable_web_page_preview": "true"})
        return True
    except Exception as exc:  # never let a Telegram hiccup kill the run
        # The error text can contain the request URL, which contains the token: log only the type.
        log.warning("Telegram send failed (%s)", type(exc).__name__)
        return False


def e(s) -> str:
    return html.escape(str(s or ""), quote=False)


def format_deal(d) -> str:
    icon, label = BADGE.get(d.qualifies, ("•", d.qualifies.upper()))
    units = f"{d.units:,} units" if d.units else "units not stated"
    price = f" · ${d.price_usd / 1e6:,.0f}M" if d.price_usd else ""
    why = WHY.get(d.qualifies, "").format(units=f"{d.units or 0:,}", total=f"{d.buyer_total_units or 0:,}",
                                          price=f"{(d.price_usd or 0) / 1e6:,.0f}")
    lines = [
        f"{icon} <b>{label}</b> · Confidence {e(d.confidence or '?')}",
        f"🏗 {e(d.title)}",
        f"📦 {units}{price}",
        f"🛒 Buyer: {e(d.buyer or 'not found, check the story')}"
        + (f" (owns ~{d.buyer_total_units:,})" if d.buyer_total_units else ""),
    ]
    if d.seller:
        lines.append(f"↩️ Seller: {e(d.seller)}")
    lines.append(f"🧑‍💼 Manager: {e(d.manager) if d.manager else 'not named: find who manages it next'}")
    lines.append(f"🔑 Why: {e(why)}")
    lines.append(f"📎 <a href=\"{e(d.link)}\">Source</a> ({e(d.source)}, {e(d.published or 'date n/a')})")
    for i, link in enumerate(x for x in (d.other_links or "").split("|") if x):
        lines.append(f"📎 <a href=\"{e(link)}\">Also reported {i + 1}</a>")
    lines.append("➡️ Move: find the asset manager or VP ops at the buyer, and the incoming manager.")
    return "\n".join(lines)


def format_summary(stats: dict) -> str:
    parts = [f"🔎 Insurebot run: {stats.get('items', 0)} feed items checked, "
             f"{stats.get('deal_like', 0)} looked like apartment deals, "
             f"{stats.get('new', 0)} new, {stats.get('qualifying', 0)} qualify."]
    if not stats.get("sec_on"):
        parts.append("SEC filings: off (set SEC_CONTACT_EMAIL).")
    if stats.get("failed_feeds"):
        parts.append("Feeds that failed: " + ", ".join(e(u) for u in stats["failed_feeds"]))
    return " ".join(parts)


def chat_ids(sender=_call) -> list[tuple[str, str]]:
    """(chat id, name) for everyone who has messaged the bot recently."""
    res = sender("getUpdates", {})
    out = {}
    for upd in res.get("result", []):
        chat = (upd.get("message") or upd.get("channel_post") or {}).get("chat") or {}
        if "id" in chat:
            out[str(chat["id"])] = chat.get("username") or chat.get("title") or chat.get("first_name", "")
    return list(out.items())
