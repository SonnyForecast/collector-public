#!/usr/bin/env python3
"""First-seen times and as-fetched versions of the TSO day-ahead load forecasts (ENTSO-E A65 / A01) for delivery day
D = tomorrow (Europe/Zurich), zones CH, DE_LU, FR (= RTE's forecast), AT, IT_NORTH (thread "Build CH balancing and
fundamentals forecasts", 9 Dec 2026: when are the TSO load forecasts available, and can one feed the 10:55 run?).

Each run fetches D's forecast and appends to data/entsoe/loadfc_seen/<yyyy-mm>.csv.gz one row per quarter-hour /
hour value ONLY when that zone's D forecast differs from the last stored version (new or revised):
    fetched_utc, zone, target_day, version (1, 2, ...), ts_utc, mw
so the first fetched_utc per (zone, target_day) is an upper bound of the publication time, and later versions keep
what a forecaster could have read at each time (point-in-time scoring). GitHub cron starts late at times: the bound
is loose by the start delay (logged). Logs print counts and times only.
    python collect_loadfc_seen.py            # D = tomorrow
    python collect_loadfc_seen.py --dry-run  # fetch, print counts, write nothing
Licence: ENTSO-E load forecast is on the free re-use list (CC BY 4.0, claude/data-licences.md)."""
import argparse
import gzip
import hashlib
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import entsoe_api as E  # noqa: E402

UTC = timezone.utc
ZH = ZoneInfo("Europe/Zurich")
DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "entsoe" / "loadfc_seen"
ZONES = {"CH": "10YCH-SWISSGRIDZ", "DE_LU": "10Y1001A1001A82H", "FR": "10YFR-RTE------C",
         "AT": "10YAT-APG------L", "IT_NORTH": "10Y1001A1001A73I"}


def native(xml):
    """Native-resolution points (not hourly means), so a revision of one quarter-hour is seen."""
    import xml.etree.ElementTree as ET
    vals = {}
    root = ET.fromstring(xml)
    for ts in E.children(root, "TimeSeries"):
        for per in E.children(ts, "Period"):
            for t, v in E.period_points(ts, per):
                vals[t] = v
    return pd.Series(vals, dtype=float).sort_index()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    token = os.environ.get("ENTSOE_TOKEN")
    if not token:
        print("SKIPPED: set the ENTSOE_TOKEN secret"); return 0
    now = datetime.now(UTC)
    d = now.astimezone(ZH).date() + timedelta(days=1)
    t0 = datetime.combine(d, datetime.min.time(), ZH).astimezone(UTC)
    t1 = datetime.combine(d + timedelta(days=1), datetime.min.time(), ZH).astimezone(UTC)
    f = OUT / f"{now:%Y-%m}.csv.gz"
    prev = pd.read_csv(f, dtype={"zone": str, "target_day": str}) if f.exists() else pd.DataFrame(
        columns=["fetched_utc", "zone", "target_day", "version", "ts_utc", "mw"])
    rows, failed = [], 0
    for zone, eic in ZONES.items():
        try:
            raw = E.fetch(token, {"documentType": "A65", "processType": "A01", "outBiddingZone_Domain": eic,
                                  "periodStart": t0.strftime("%Y%m%d%H%M"), "periodEnd": t1.strftime("%Y%m%d%H%M")})
            E.check_units(raw, E.POWER, f"loadfc {zone}")
            s = native(raw) if raw else pd.Series(dtype=float)
        except Exception as ex:
            print(f"FAILED {zone}: {str(ex)[:120]}"); failed += 1; continue
        if not len(s):
            print(f"{zone} {d}: not published yet"); continue
        sig = hashlib.sha1(s.round(1).to_json(date_format="iso").encode()).hexdigest()
        old = prev[(prev.zone == zone) & (prev.target_day == str(d))]
        ver = int(old.version.max()) if len(old) else 0
        if ver:
            last = old[old.version == ver]
            ls = pd.Series(last.mw.values, index=pd.to_datetime(last.ts_utc, utc=True)).sort_index()
            ls.index.name = None
            if hashlib.sha1(ls.round(1).to_json(date_format="iso").encode()).hexdigest() == sig:
                print(f"{zone} {d}: unchanged (version {ver}, {len(s)} points)"); continue
        print(f"{zone} {d}: version {ver + 1}, {len(s)} points, fetched {now:%H:%M} UTC")
        rows += [{"fetched_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "zone": zone, "target_day": str(d),
                  "version": ver + 1, "ts_utc": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "mw": round(v, 1)}
                 for t, v in s.items()]
    if rows and not args.dry_run:
        OUT.mkdir(parents=True, exist_ok=True)
        out = pd.concat([prev, pd.DataFrame(rows)], ignore_index=True)
        with gzip.open(f, "wt") as fh:
            out.to_csv(fh, index=False)
        print(f"stored {len(rows)} rows; file {len(out)} rows")
    return 1 if failed == len(ZONES) else 0


if __name__ == "__main__":
    sys.exit(main())
