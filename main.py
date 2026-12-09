"""Insurebot command line.

  python main.py deals      National: check deal-news feeds and SEC filings for 1,000+ unit purchases.
  python main.py forget "Name"   Remove a wrongly learned buyer from the big-buyer list.
  python main.py chatid     Print the Telegram chat id of anyone who has messaged the bot.
  python main.py inspect    Download the DCAD ZIP and print its files, columns and sample rows.
  python main.py scan       Weekly job: download, snapshot, diff, write the sales events file.
  python main.py backfill   Same as scan, using a longer lookback (BACKFILL_DAYS, default 90).
  python main.py enrich     Re-run enrichment on the latest sales file without downloading.
  python main.py scan --zip path/to/file.zip   Use a ZIP you already downloaded.
"""
import argparse
import logging
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from insurebot import config, dcad, deals, enrich, telegram


def run_scan(zip_path: Path | None, lookback: int) -> int:
    today = date.today()
    zip_path = zip_path or dcad.download_zip()
    current = dcad.load_multifamily(zip_path)
    prev_path = dcad.latest_snapshot(before=today)
    previous = dcad.load_snapshot(prev_path) if prev_path else None
    if previous is None:
        logging.info("No earlier snapshot: this run only catches recent deed dates.")
    events = dcad.find_sales(current, previous, today, lookback_days=lookback)
    dcad.save_snapshot(current, today)
    out = dcad.write_events(events, today)
    enriched_path = run_enrich(events, current, today)
    known = sum(1 for e in events if e.units is not None)
    print(f"{len(current)} multifamily accounts | {len(events)} sales found "
          f"({known} with unit counts, {len(events) - known} units unknown) -> {out}")
    by_month = {}
    for e in events:
        if e.deed_date and e.units is not None:
            by_month[e.deed_date[:7]] = by_month.get(e.deed_date[:7], 0) + 1
    if by_month:
        print("Sales with known units by deed month: " +
              ", ".join(f"{m}: {n}" for m, n in sorted(by_month.items())))
    for e in events[:10]:
        print(f"  {e.deed_date or '?':10} {str(e.units or '?'):>5}u  {e.owner[:40]:40} {e.address}  [{'|'.join(e.reasons)}]")
    print(f"Enriched file -> {enriched_path}")
    return 0


def run_enrich(events, props, today):
    fetch = enrich.http_json if config.ENRICH_ONLINE else None
    rows = enrich.enrich_events(events, props, fetch=fetch)
    matched = sum(1 for r in rows if r.taxpayer_number)
    portfolios = sum(1 for r in rows if r.portfolio_props >= 3)
    print(f"Enrichment: {matched}/{len(rows)} matched a franchise-tax record, "
          f"{portfolios} buyers own 3+ Dallas County multifamily properties")
    return enrich.write_enriched(events, rows, today)


def enrich_latest() -> int:
    events_dir = config.DATA_DIR / "events"
    files = sorted(events_dir.glob("sales_*.csv")) if events_dir.exists() else []
    snap = dcad.latest_snapshot(before=date.max)
    if not files or not snap:
        print("No sales file or snapshot yet: run backfill first.")
        return 1
    events = enrich.load_events(files[-1])
    print(f"Enriched file -> {run_enrich(events, dcad.load_snapshot(snap), date.today())}")
    return 0


def run_deals() -> int:
    found, path, stats = deals.run(date.today())
    print(f"{len(found)} new qualifying deals -> {path}")
    for d in found:
        units = f"{d.units:,}u" if d.units else "?u"
        total = f" (buyer owns {d.buyer_total_units:,})" if d.buyer_total_units else ""
        print(f"  [{d.qualifies} {d.confidence}] {units} {d.buyer or '?'}{total} | {d.title[:90]} | {d.link}")
        telegram.send(telegram.format_deal(d))
    if stats.get("failed_feeds"):
        print("Feed failed: " + ", ".join(stats["failed_feeds"]))
    mode = config.TELEGRAM_RUN_SUMMARY
    hour_now = datetime.now(timezone.utc).hour
    if found or mode == "always" or (mode == "daily" and hour_now == config.SUMMARY_HOUR_UTC):
        telegram.send(telegram.format_summary(stats))
    if not telegram.enabled():
        print("Telegram not configured: set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in Railway")
    return 0


def show_chat_ids() -> int:
    if not config.TELEGRAM_BOT_TOKEN:
        print("Set TELEGRAM_BOT_TOKEN in Railway first.")
        return 1
    ids = telegram.chat_ids()
    if not ids:
        print("No messages found. Send your bot any message in Telegram, then run this again.")
    for chat_id, name in ids:
        print(f"TELEGRAM_CHAT_ID={chat_id}   ({name})")
    return 0


def main(argv=None) -> int:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["deals", "forget", "chatid", "inspect", "scan", "backfill", "enrich"])
    ap.add_argument("name", nargs="?", help="buyer name for `forget`")
    ap.add_argument("--zip", type=Path, help="use a local DCAD ZIP instead of downloading")
    args = ap.parse_args(argv)

    if args.command == "deals":
        return run_deals()
    if args.command == "forget":
        names = [n.strip() for n in (args.name or os.getenv("FORGET_BUYERS", "")).split(";") if n.strip()]
        for n in names:
            removed = deals.forget_buyer(config.DATA_DIR / "deals" / "known_buyers.csv", n)
            print(f"Removed {removed} row(s) for {n!r} from the big-buyer list")
        return 0
    if args.command == "chatid":
        return show_chat_ids()
    if args.command == "inspect":
        zip_path = args.zip or dcad.download_zip()
        print(dcad.inspect_zip(zip_path))
        return 0
    if args.command == "enrich":
        return enrich_latest()
    lookback = config.LOOKBACK_DAYS
    if args.command == "backfill":
        lookback = int(os.getenv("BACKFILL_DAYS", "90"))
    return run_scan(args.zip, lookback)


if __name__ == "__main__":
    sys.exit(main())
