#!/usr/bin/env python3
"""EXAA 10:15 auction results from the public results page of exaa.at (21 Dec 2026; DE and AT 28 Dec 2026).

ENTSO-E carries the EXAA auction for DE-LU and AT only (collect_entsoe_exaa.py); the site is the only free source for
FR, BE and NL, and a second source for DE and AT (zone labels as on the site: DE = the DE-LU auction). Site values are
stored apart from the ENTSO-E files and never replace them. The page shows the latest few delivery days only (4-6), so
a missed day cannot be fetched later.
    GET https://www.exaa.at/data/trading-results                          {"days": [...], "regions": [...]}
    GET .../trading-results?delivery_day=D&market=FR&auction=grey         {"auction_day", "data": {"h"/"q"/"b": [...]}}
auction: grey = the 10:15 auction (market_coupling = 12:00, green = Green Power; both optional).

Writes into the data repo (env DATA_ROOT), one file per delivery month (rewritten daily, so kept small):
    data/exaa/site_<YYYY-MM>.csv.gz   delivery (Europe/Zurich day), zone, auction, kind (h hours, q quarters, b blocks),
        product (label as published, so clock-change days stay unambiguous), price (EUR/MWh), volume (as published),
        auction_day, first_seen (UTC time of the run that first read the value)
A value that is revised later gets a second row with its own first_seen; the first published row is never changed.
Volumes are thin: a price with volume 0 is not a traded price.
Exchange-owned data: research use only, a Wiener Boerse licence is needed before any commercial use.
Logs print counts and dates only.

    python collect_exaa_site.py [--zones FR,BE,NL[,DE,AT]] [--auctions grey]"""
import argparse
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

URL = "https://www.exaa.at/data/trading-results"
OUT = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent)) / "data" / "exaa"
KEY = ["delivery", "zone", "auction", "kind", "product"]
COLS = KEY + ["price", "volume", "auction_day", "first_seen"]
S = requests.Session()


def get(params=None, tries=4):
    last = ""
    for i in range(tries):
        try:
            r = S.get(URL, params=params, timeout=60)
            if r.status_code == 200:
                return r.json()
            last = f"HTTP {r.status_code}"
        except (requests.RequestException, ValueError) as e:
            last = type(e).__name__
        if i < tries - 1:
            time.sleep(5 * (i + 1))
    raise RuntimeError(last)


def fetch(day, zone, auction, seen):
    j = get({"delivery_day": day, "market": zone, "auction": auction})
    if not isinstance(j, dict):              # a day without results is an empty list
        return []
    return [{"delivery": day, "zone": zone, "auction": auction, "kind": kind, "product": p["Product"],
             "price": p.get("Price"), "volume": p.get("Volume"), "auction_day": p.get("AuctionDay") or j.get("auction_day"),
             "first_seen": seen}
            for kind, items in (j.get("data") or {}).items() for p in items]


def merge_write(rows):
    """Append values not stored yet; stored rows stay as they are. Returns the number of new rows."""
    new, added = pd.DataFrame(rows, columns=COLS), 0
    new[["price", "volume"]] = new[["price", "volume"]].apply(pd.to_numeric)
    new = new[new.price.notna()]
    OUT.mkdir(parents=True, exist_ok=True)
    for month, x in new.groupby(new.delivery.str[:7]):
        f = OUT / f"site_{month}.csv.gz"
        old = pd.read_csv(f) if f.exists() else None
        if old is not None:
            last = old.sort_values("first_seen", kind="stable").drop_duplicates(KEY, keep="last")
            m = x.merge(last[KEY + ["price", "volume"]], on=KEY, how="left", suffixes=("", "_old"))
            same = (m.price == m.price_old) & ((m.volume == m.volume_old) | (m.volume.isna() & m.volume_old.isna()))
            x = x[~same.values]
        if x.empty:
            continue
        added += len(x)
        out = x if old is None else pd.concat([old, x])
        out.sort_values(KEY + ["first_seen"], kind="stable")[COLS].to_csv(f, index=False, compression={"method": "gzip", "mtime": 0})
    return added


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--zones", default="FR,BE,NL")
    ap.add_argument("--auctions", default="grey")
    a = ap.parse_args()
    seen, rows, failed = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), [], 0
    days = sorted(get()["days"])
    for day in days:
        for zone in a.zones.split(","):
            for auction in a.auctions.split(","):
                try:
                    r = fetch(day, zone, auction, seen)
                    print(f"{day} {zone} {auction}: {len(r)} products", flush=True)
                    rows += r
                except Exception as e:
                    failed += 1
                    print(f"{day} {zone} {auction}: FAILED {type(e).__name__}", flush=True)
                time.sleep(0.5)
    print(f"EXAA site: {len(days)} days shown, {len(rows)} products read, {merge_write(rows)} new, {failed} failed", flush=True)
    return 1 if failed or not rows else 0


if __name__ == "__main__":
    sys.exit(main())
