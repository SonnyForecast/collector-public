#!/usr/bin/env python3
"""ENTSO-E total load: day-ahead forecast and actual, hourly, for CH and its neighbours.

ENTSO-E Transparency Platform REST API (free token, repository secret ENTSOE_TOKEN; without it the script skips):
  documentType A65 (system total load), processType A01 = day-ahead forecast, A16 = realised (actual)
Writes data/entsoe/load_<zone>_<year>.csv: ts_utc (interval start), forecast_mw, actual_mw (hourly means; quarter-hour
zones averaged). Past years are fetched once; the current and previous year are refreshed every run.

Timing for the 07:00 Swiss issue on D−1: the day-ahead load forecast for D is published by ENTSO-E rules before the
day-ahead gate (~10:00 on D−1 at the latest, often D−2), so a model must still treat it as known only if a vintage
check confirms it; actual load of D−2 and earlier hours of D−1 is published within about an hour.

    python collect_entsoe_load.py                 # 2023 .. current year
    python collect_entsoe_load.py 2024 2025       # given years
    python collect_entsoe_load.py --ring [years]  # ring zones NL BE DK_1 DK_2 PL CZ, default 2021 .. current year
    python collect_entsoe_load.py --at [years]    # Austria, default 2021 .. current year
    python collect_entsoe_load.py --de-pre-split 2015 2016 2017 2018
        DE_LU before the bidding-zone split (delivery before 1 Oct 2018 00:00 CET): Germany + Luxembourg (country
        areas, summed; Luxembourg gaps interpolated up to a day) into load_DE_LU_<year>.csv. Hours from the split on
        are kept as stored (DE_LU zone).
"""
import os
import sys
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

import entsoe_api

import os as _os
# Data folder: the checked-out private data repo (env DATA_ROOT); default = next to this script
DATA_HOME = Path(_os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))

OUT = DATA_HOME / "data" / "entsoe"
FIRST_YEAR = 2023
ZONES = {"CH": "10YCH-SWISSGRIDZ", "DE_LU": "10Y1001A1001A82H", "FR": "10YFR-RTE------C",
         "IT_NORTH": "10Y1001A1001A73I"}
PROCESS = {"forecast_mw": "A01", "actual_mw": "A16"}
# --ring (2 Dec 2026): north-western ring zones, same file format, from 2021. Day-ahead forecasts are
# stored as last published (no vintage), so models use them for the 10:30 issue only.
RING_ZONES = {"NL": "10YNL----------L", "BE": "10YBE----------2", "DK_1": "10YDK-1--------W",
              "DK_2": "10YDK-2--------M", "PL": "10YPL-AREA-----S", "CZ": "10YCZ-CEPS-----N"}
RING_FIRST_YEAR = 2021
# --at (28 Dec 2026): Austria, same file format, from 2021 (day-ahead load forecast + actual). Opt-in; default unchanged.
AT_ZONES = {"AT": "10YAT-APG------L"}
PRE_SPLIT = ["10Y1001A1001A83F", "10YLU-CEGEDEL-NQ"]        # Germany, Luxembourg (country areas)
SPLIT = pd.Timestamp("2018-10-01 00:00", tz="Europe/Berlin").tz_convert("UTC")


def fetch(token, eic, process, start, end):
    return entsoe_api.fetch(token, {"documentType": "A65", "processType": process, "outBiddingZone_Domain": eic,
                                    "periodStart": start.strftime("%Y%m%d%H%M"), "periodEnd": end.strftime("%Y%m%d%H%M")})


def parse(xml_bytes) -> pd.Series:
    # complete_hours: the newest hour of a fetch can hold only some of its quarters (IT_NORTH, Dec 2026: stored at
    # 0.5-0.66 x the final value until the next run); such an hour is left out and taken from a later fetch.
    return entsoe_api.parse_series(xml_bytes, complete_hours=True)


# Provisional actual load: hours newer than PROVISIONAL_HOURS whose actual is below MIN_RATIO x the day-ahead forecast
# are not stored yet (the stored value, if any, is kept; a later run stores the published final value). IT_NORTH
# publishes the last hour of the local day at about half its final value for several hours (23-26 Dec 2026).
# Zones not listed are stored as published.
PROVISIONAL_HOURS = 36
PROVISIONAL_MIN_RATIO = {"IT_NORTH": 0.7}


def drop_provisional(df, zone):
    lim = PROVISIONAL_MIN_RATIO.get(zone)
    if lim is None or df.empty or "actual_mw" not in df or "forecast_mw" not in df:
        return df
    recent = df.index >= pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=PROVISIONAL_HOURS)
    low = recent & (df["actual_mw"] < lim * df["forecast_mw"]).to_numpy()
    if low.any():
        df = df.copy()
        df.loc[low, "actual_mw"] = float("nan")
        print(f"  {zone}: {int(low.sum())} recent actual hours below {lim} x forecast not stored yet")
    return df


# ENTSOE_LOAD_DAYS=N: fetch only the last N days (merged into the stored year files, older values kept). Unset = full
# current and previous year as before.
RECENT_DAYS = int(os.environ.get("ENTSOE_LOAD_DAYS", "0") or 0)


def year(token, zone, eic, y):
    # the API allows at most one year per request: [Jan 1 00:00 UTC, Jan 1 00:00 UTC next year)
    start = datetime(y, 1, 1, tzinfo=timezone.utc)
    if RECENT_DAYS:                     # fast refresh (energy_charts.yml parts=load): only the last N days
        start = max(start, (datetime.now(timezone.utc) - timedelta(days=RECENT_DAYS)).replace(
            hour=0, minute=0, second=0, microsecond=0))
    end = min(datetime(y + 1, 1, 1, tzinfo=timezone.utc),
              datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) + timedelta(days=2))
    cols = {}
    for col, proc in PROCESS.items():
        parts = []
        for m in (1, 4, 7, 10):          # quarters: whole-year requests time out on the server (FR 2025, error 599)
            q0 = datetime(y, m, 1, tzinfo=timezone.utc)
            q1 = min(end, datetime(y + (m == 10), 1 if m == 10 else m + 3, 1, tzinfo=timezone.utc))
            if q0 >= q1:
                break
            if q1 <= start:
                continue
            q0 = max(q0, start)
            try:
                parts.append(parse(fetch(token, eic, proc, q0, q1)))
            except Exception as e:  # keep the other quarters and series; the merge below keeps older values
                print("  FAILED", zone, y, col, q0.date(), e)
            time.sleep(1)
        parts = [x for x in parts if len(x)]
        cols[col] = pd.concat(parts).sort_index() if parts else pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
        cols[col] = cols[col][~cols[col].index.duplicated(keep="last")]
    df = pd.DataFrame(cols)
    if df.empty:
        return df
    df.index = pd.DatetimeIndex(df.index)
    df = df[(df.index >= pd.Timestamp(f"{y}-01-01", tz="UTC")) & (df.index < pd.Timestamp(f"{y + 1}-01-01", tz="UTC"))]
    df.index.name = "ts_utc"
    return df.round(1)


def de_pre_split(token, years):
    """DE_LU load before the split = Germany + Luxembourg."""
    for y in [y for y in years if y <= 2018]:
        f = OUT / f"load_DE_LU_{y}.csv"
        de = year(token, "DE", PRE_SPLIT[0], y)
        lu = year(token, "LU", PRE_SPLIT[1], y)
        if de.empty:
            print("load DE pre-split", y, "nothing returned"); continue
        lu = lu.reindex(de.index).interpolate(limit=24, limit_area="inside") if len(lu) else lu
        df = de.add(lu) if len(lu) else de          # no Luxembourg series: Germany alone (warned below)
        df = df[df.index < SPLIT].round(1)
        if f.exists():                         # keep the stored DE_LU hours (from the split on)
            prev = pd.read_csv(f, index_col="ts_utc", parse_dates=["ts_utc"])
            df = prev.combine_first(df)
        df.index.name = "ts_utc"
        df.sort_index().to_csv(f)
        print("load DE_LU (DE+LU before the split)", y, len(df), "hours,", df.notna().sum().to_dict(),
              "LU hours", int(lu.notna().all(axis=1).sum()) if len(lu) else 0)
    return 0


def main(years, zones=None):
    zones = zones or ZONES
    token = os.environ.get("ENTSOE_TOKEN")
    if not token:
        print("SKIPPED: set the ENTSOE_TOKEN secret (free API token from the ENTSO-E Transparency Platform)")
        return 0
    OUT.mkdir(parents=True, exist_ok=True)
    this = date.today().year
    if RECENT_DAYS:
        first = (datetime.now(timezone.utc) - timedelta(days=RECENT_DAYS)).year
        years = [y for y in years if y >= first]
    for y in years:
        for zone, eic in zones.items():
            f = OUT / f"load_{zone}_{y}.csv"
            if f.exists() and y < this - 1:
                continue
            df = drop_provisional(year(token, zone, eic, y), zone)
            if f.exists():                     # never lose values a failed request did not return
                prev = pd.read_csv(f, index_col="ts_utc", parse_dates=["ts_utc"])
                df = df.reindex(columns=list(PROCESS)).combine_first(prev) if len(df) else prev
                df.index.name = "ts_utc"
            if len(df):
                df.to_csv(f)
            print("load", zone, y, len(df), "hours,", df.notna().sum().to_dict())
    return 0


if __name__ == "__main__":
    args = [int(a) for a in sys.argv[1:] if a.isdigit()]
    if "--de-pre-split" in sys.argv:
        tok = os.environ.get("ENTSOE_TOKEN")
        sys.exit(de_pre_split(tok, args or [2015, 2016, 2017, 2018]) if tok else print("SKIPPED: no ENTSOE_TOKEN"))
    if "--ring" in sys.argv:
        sys.exit(main(args or list(range(RING_FIRST_YEAR, date.today().year + 1)), RING_ZONES))
    if "--at" in sys.argv:
        yrs = args or list(range(RING_FIRST_YEAR, date.today().year + 1))
        missing = [y for y in yrs if not (OUT / f"load_AT_{y}.csv").exists()]
        if missing and RECENT_DAYS:          # first run: fetch the years not stored yet in full, once
            keep, RECENT_DAYS = RECENT_DAYS, 0
            main(missing, AT_ZONES)
            RECENT_DAYS = keep
        sys.exit(main(yrs, AT_ZONES))
    sys.exit(main(args or list(range(FIRST_YEAR, date.today().year + 1))))
