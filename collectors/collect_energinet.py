#!/usr/bin/env python3
"""Danish generation by price area from Energinet's Energi Data Service (fallback for ENTSO-E A75 DK_1).

Why (1 Dec 2026, data / planning chat): ENTSO-E stopped publishing actual generation per type for DK_1 on
4 Nov 2026 07:45 UTC (seen in our files and in an independent ENTSO-E mirror; DK_1 load and prices still current).
The DNN-ring work adds DK1 / DK2, so we take the same quantities from the Danish TSO directly.

Source: https://api.energidataservice.dk, dataset ElectricityProdex5MinRealtime (5-min, near real time, per price area).
Licence: CC BY 4.0, credit "Source: Energinet (www.energidataservice.dk)". No token needed.

Output (DATA_ROOT, i.e. the private HPFC-data repo): data/energinet/prodex_<DK1|DK2>_<year>.csv, hourly means in MW,
index ts_utc (hour start), columns offshore_wind, onshore_wind, solar, thermal_lt100mw, thermal_ge100mw (the latter two
are Energinet's "production < / >= 100 MW" plants, mostly CHP). These are realtime values, revised later by the
settlement dataset; as model inputs use values of D-2 and older, as for the ENTSO-E actuals.

    python collect_energinet.py                       # refresh the last 2 months (default, daily)
    python collect_energinet.py --start 2022-01-01    # backfill from a date
"""
import argparse
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "energinet"
API = "https://api.energidataservice.dk/dataset/ElectricityProdex5MinRealtime"
AREAS = ["DK1", "DK2"]
COLS = {"OffshoreWindPower": "offshore_wind", "OnshoreWindPower": "onshore_wind", "SolarPower": "solar",
        "ProductionLt100MW": "thermal_lt100mw", "ProductionGe100MW": "thermal_ge100mw"}
STALE_HOURS = 24


def fetch_month(area, m0, m1):
    """One area, one window [m0, m1) in UTC; returns hourly means."""
    params = {"start": m0.strftime("%Y-%m-%dT%H:%M"), "end": m1.strftime("%Y-%m-%dT%H:%M"), "timezone": "UTC",
              "filter": '{"PriceArea":["%s"]}' % area, "columns": "Minutes5UTC," + ",".join(COLS), "limit": 0}
    for attempt in range(4):
        try:
            r = requests.get(API, params=params, timeout=120)
            r.raise_for_status()
            recs = r.json().get("records", [])
            break
        except Exception as e:            # log the error class only (no URL / body in public logs)
            print(f"  retry {area} {m0:%Y-%m} ({type(e).__name__})")
            time.sleep(10 * (attempt + 1))
    else:
        raise RuntimeError(f"failed {area} {m0:%Y-%m}")
    if not recs:
        return pd.DataFrame()
    df = pd.DataFrame(recs)
    df.index = pd.to_datetime(df.pop("Minutes5UTC")).dt.tz_localize("UTC")
    df = df.rename(columns=COLS)[list(COLS.values())].astype(float)
    df = df[(df.index >= m0) & (df.index < m1)]
    return df.resample("1h").mean().dropna(how="all")


def months(start, end):
    m = datetime(start.year, start.month, 1, tzinfo=timezone.utc)
    while m < end:
        n = datetime(m.year + (m.month == 12), 1 if m.month == 12 else m.month + 1, 1, tzinfo=timezone.utc)
        yield max(m, start), min(n, end)
        m = n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", help="UTC date to fetch from (default: 1st of the previous month)")
    a = ap.parse_args()
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    start = (datetime.fromisoformat(a.start).replace(tzinfo=timezone.utc) if a.start
             else (now.replace(day=1, hour=0) - timedelta(days=1)).replace(day=1))
    OUT.mkdir(parents=True, exist_ok=True)
    rc = 0
    for area in AREAS:
        frames = []
        for m0, m1 in months(start, now + timedelta(hours=1)):
            try:
                df = fetch_month(area, m0, m1)
                if len(df):
                    frames.append(df)
            except RuntimeError as e:
                print("  FAILED", e); rc = 1
            time.sleep(5)                  # the API answers HTTP errors (rate limit) when called faster
        new = pd.concat(frames) if frames else pd.DataFrame()
        for y in sorted(set(new.index.year)) if len(new) else []:
            f = OUT / f"prodex_{area}_{y}.csv"
            df = new[new.index.year == y]
            if f.exists():
                prev = pd.read_csv(f, index_col="ts_utc", parse_dates=["ts_utc"])
                df = df.combine_first(prev)
            df.index.name = "ts_utc"
            df.sort_index().round(1).to_csv(f)
            print(f"{area} {y}: {len(df)} hours, {df.index.min():%Y-%m-%d} .. {df.index.max():%Y-%m-%d %H:%M} UTC")
        last = new.index.max() if len(new) else None
        if last is None or (now - last).total_seconds() / 3600 > STALE_HOURS:
            print(f"::error::STALE energinet {area}: last hour {last}"); rc = 1
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
