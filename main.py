"""Insurebot command line.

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
from datetime import date
from pathlib import Path

from insurebot import config, dcad, enrich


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


def main(argv=None) -> int:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["inspect", "scan", "backfill", "enrich"])
    ap.add_argument("--zip", type=Path, help="use a local DCAD ZIP instead of downloading")
    args = ap.parse_args(argv)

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
