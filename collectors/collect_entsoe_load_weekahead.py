#!/usr/bin/env python3
"""ENTSO-E week-ahead total load forecast (documentType A65, processType A31) for CH and its neighbours.

Research input for spot-ensemble (29 Nov 2026): the day-ahead load forecast (A01) comes too late for the 07:00 issue on
D-1, the week-ahead one is published by rule on the last working day before the week, so it is known at 07:00 on D-1
for every delivery day. Its shape varies by TSO (often daily min and max as two series, sometimes hourly), so every
point is kept raw: one row per (series, interval start).

Writes data/entsoe/load_weekahead_<zone>.csv: ts_utc (interval start), series (0, 1, ... in document order),
resolution (PT60M, P1D, ...), mw. A run prints the structure of the newest document for each zone.

    python collect_entsoe_load_weekahead.py                 # 2023-01-01 .. today + 14 days
    python collect_entsoe_load_weekahead.py --start 2026-11-01
"""
import argparse
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

import entsoe_api
from entsoe_api import children, find

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "entsoe"
ZONES = {"CH": "10YCH-SWISSGRIDZ", "DE_LU": "10Y1001A1001A82H", "FR": "10YFR-RTE------C",
         "IT_NORTH": "10Y1001A1001A73I", "AT": "10YAT-APG------L"}


def step_of(res):
    m = re.fullmatch(r"PT(\d+)M", res)
    if m:
        return pd.Timedelta(minutes=int(m.group(1)))
    m = re.fullmatch(r"P(\d+)D", res)
    if m:
        return pd.Timedelta(days=int(m.group(1)))
    m = re.fullmatch(r"PT(\d+)H", res)
    if m:
        return pd.Timedelta(hours=int(m.group(1)))
    raise ValueError(res)


def parse(xml_bytes, describe=False):
    rows = []
    if not xml_bytes:
        return rows
    root = ET.fromstring(xml_bytes)
    if describe:
        c = find(root, "createdDateTime")
        print("   created", c.text if c is not None else "?", "| TimeSeries:", len(children(root, "TimeSeries")))
    for k, ts in enumerate(children(root, "TimeSeries")):
        bt = find(ts, "businessType")
        for per in children(ts, "Period"):
            start = pd.Timestamp(find(per, "start").text)
            res = find(per, "resolution").text
            step = step_of(res)
            pts = children(per, "Point")
            if describe and per is children(ts, "Period")[-1]:
                print(f"   series {k} businessType {bt.text if bt is not None else '-'} res {res} "
                      f"last period start {start} points {len(pts)} first values "
                      f"{[find(p, 'quantity').text for p in pts[:4]]}")
            for p in pts:
                rows.append((start + (int(find(p, "position").text) - 1) * step, k, res,
                             float(find(p, "quantity").text)))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2023-01-01")
    a = ap.parse_args()
    token = os.environ.get("ENTSOE_TOKEN")
    if not token:
        print("SKIPPED: no ENTSOE_TOKEN")
        return 0
    OUT.mkdir(parents=True, exist_ok=True)
    t0 = pd.Timestamp(a.start, tz="UTC")
    t_end = pd.Timestamp(datetime.now(timezone.utc).date() + timedelta(days=14), tz="UTC")
    for zone, eic in ZONES.items():
        print(zone)
        rows, q = [], t0
        while q < t_end:
            q1 = min(q + pd.DateOffset(months=3), t_end)
            try:
                x = entsoe_api.fetch(token, {"documentType": "A65", "processType": "A31", "outBiddingZone_Domain": eic,
                                             "periodStart": q.strftime("%Y%m%d%H%M"),
                                             "periodEnd": q1.strftime("%Y%m%d%H%M")})
                docs = x if isinstance(x, list) else [x]
                for i, d in enumerate(docs):
                    rows += parse(d, describe=(q1 == t_end and i == len(docs) - 1))
            except Exception as e:
                print("  FAILED", zone, q.date(), e)
            time.sleep(1)
            q = q1
        df = pd.DataFrame(rows, columns=["ts_utc", "series", "resolution", "mw"])
        f = OUT / f"load_weekahead_{zone}.csv"
        if f.exists():
            old = pd.read_csv(f, parse_dates=["ts_utc"])
            df = pd.concat([old, df])
        if df.empty:
            print("  no data"); continue
        df["ts_utc"] = pd.to_datetime(df.ts_utc, utc=True)
        df = df.drop_duplicates(["ts_utc", "series", "resolution"], keep="last").sort_values(["ts_utc", "series"])
        df.to_csv(f, index=False)
        print(f"  {len(df)} rows, {df.ts_utc.min()} .. {df.ts_utc.max()}, resolutions "
              f"{df.resolution.value_counts().to_dict()}, series {sorted(df.series.unique().tolist())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
