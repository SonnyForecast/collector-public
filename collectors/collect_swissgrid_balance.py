#!/usr/bin/env python3
"""Swissgrid control-area balance and control energy, 15 min (thread "Build CH balancing and fundamentals
forecasts", 9 Dec 2026: CH NRV and aFRR / mFRR energy prices need a longer history than ENTSO-E's A86 from Apr 2026).

Sources (links are scraped from the pages because the /dam/jcr:<id>/ part changes per file):
  https://www.swissgrid.ch/en/home/operation/grid-data/control-energy-system-balance.html
    control-area-balance-<Y>.csv              UTC, interval start: covered aFRR+/- , SA mFRR+/-, DA mFRR+/- demand,
                                              NRV+ (import) / NRV- (export), FRCE+/-, total system imbalance, AE price
    Ausgleichsenergie-und-Regelenergie-<Y>.csv  LOCAL time (Europe/Zurich), interval start (its 01.01. 00:00 row equals
                                              the balance file's 31.12. 23:00 UTC row): aFRR/mFRR +/- offered,
                                              activated, average price, costs
  https://www.swissgrid.ch/en/home/operation/grid-data/generation.html
    EnergieUebersichtCH-<Y>.xlsx (2020 ->)    sheet Zeitreihen0h15, local time, interval END: control-energy and
                                              balance columns kept (older history for the same quantities)
Writes data/swissgrid/balance/{control_area_balance,control_energy,energieuebersicht}_<Y>.csv.gz, ts_utc = interval
start, original column names (units in the names). Newer fetch wins per cell.
    python collect_swissgrid_balance.py                   # current-year CSVs (+ current-year xlsx)
    python collect_swissgrid_balance.py --history         # also every linked xlsx year
    python collect_swissgrid_balance.py --dry-run         # fetch + parse, print shapes / headers, write nothing
Licence: Swissgrid states no open licence -> research use only (claude/data-licences.md). Logs: counts, dates, headers."""
import argparse
import gzip
import io
import os
import re
import sys
from pathlib import Path

import pandas as pd
import requests

BASE = "https://www.swissgrid.ch"
PAGES = {"balance": "/en/home/operation/grid-data/control-energy-system-balance.html",
         "overview": "/en/home/operation/grid-data/generation.html"}
DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "swissgrid" / "balance"
UA = {"User-Agent": "Mozilla/5.0 (research data collector)"}
KEEP_XLSX = re.compile(r"regel|ausgleich|balance|control|imbalance|verbrauch|produktion|consumption|production",
                       re.I)


def get(url, tries=4):
    last = ""
    for i in range(tries):
        try:
            r = requests.get(url, headers=UA, timeout=120)
            if r.status_code == 200:
                return r.content
            last = str(r.status_code)
        except requests.RequestException as e:
            last = type(e).__name__
    raise RuntimeError(f"swissgrid: {last}")


def links(page):
    html = get(BASE + PAGES[page]).decode("utf-8", "replace")
    out = sorted(set(re.findall(r'href="([^"]+\.(?:csv|xlsx))"', html, re.I)))
    return [u if u.startswith("http") else BASE + u for u in out]


def local_index(s, end_label=False, fmt="%d.%m.%Y %H:%M"):
    t = pd.to_datetime(s, format=fmt)
    if end_label:
        t = t - pd.Timedelta(minutes=15)
    t = t.dt.tz_localize("Europe/Zurich", ambiguous="infer", nonexistent="shift_forward")
    return pd.DatetimeIndex(t.dt.tz_convert("UTC"))


def read_csv(raw, utc):
    d = pd.read_csv(io.BytesIO(raw), sep=";", dtype=str)
    d = d.dropna(how="all")
    tcol = d.columns[0]
    if utc:
        idx = pd.DatetimeIndex(pd.to_datetime(d[tcol], format="%d.%m.%Y %H:%M").dt.tz_localize("UTC"))
    else:
        idx = local_index(d[tcol])
    d = d.drop(columns=[tcol]).apply(pd.to_numeric, errors="coerce")
    d.index = idx
    d.index.name = "ts_utc"
    return d


def read_xlsx(raw):
    x = pd.read_excel(io.BytesIO(raw), sheet_name="Zeitreihen0h15", header=0, dtype=object)
    x = x.iloc[1:]                                     # second header row = units
    tcol = x.columns[0]
    keep = [c for c in x.columns[1:] if KEEP_XLSX.search(str(c))]
    ts = x[tcol].astype(str).str.slice(0, 16)
    # files whose first row is 00:15 label the interval END (2020-2024); 00:00 = interval START (2025, 2026)
    end_label = ts.iloc[0].endswith("00:15")
    d = x[keep].apply(pd.to_numeric, errors="coerce")
    # cells are datetimes in some years (2020, 2026) and "dd.mm.yyyy HH:MM" strings in others (2021-2025)
    fmt = "%d.%m.%Y %H:%M" if "." in ts.iloc[0][:6] else "%Y-%m-%d %H:%M"
    naive = pd.to_datetime(ts, format=fmt) - (pd.Timedelta(minutes=15) if end_label else pd.Timedelta(0))
    y = naive.iloc[0].year if naive.iloc[0].month == 1 else naive.iloc[0].year + 1
    start = pd.Timestamp(f"{y}-01-01", tz="Europe/Zurich").tz_convert("UTC")
    n_year = int((pd.Timestamp(f"{y + 1}-01-01", tz="Europe/Zurich") - pd.Timestamp(f"{y}-01-01", tz="Europe/Zurich"))
                 / pd.Timedelta(minutes=15))
    if len(naive) == n_year and naive.iloc[0] == pd.Timestamp(f"{y}-01-01"):
        # one row per quarter-hour in order (the DST hour is listed twice in autumn): positional UTC index
        d.index = pd.date_range(start, periods=n_year, freq="15min")
        how = "positional"
    else:
        # incomplete year: local labels, autumn DST duplicates that cannot be told apart are dropped
        loc = naive.dt.tz_localize("Europe/Zurich", ambiguous="NaT", nonexistent="NaT")
        keep_rows = loc.notna().values
        d = d[keep_rows]
        d.index = pd.DatetimeIndex(loc[keep_rows].dt.tz_convert("UTC"))
        how = f"local labels, {int((~keep_rows).sum())} ambiguous rows dropped"
    print(f"   xlsx time label: {'end' if end_label else 'start'} (first row {ts.iloc[0]}), {len(ts)} rows, {how}",
          flush=True)
    d.index.name = "ts_utc"
    return d


def store(name, df, dry):
    df = df[~df.index.duplicated(keep="last")].sort_index()
    for y, part in df.groupby(df.index.year):
        print(f"{name} {y}: {len(part)} rows x {part.shape[1]} cols, {part.index.min()}..{part.index.max()}, "
              f"steps {part.index.to_series().diff().value_counts().head(2).to_dict()}", flush=True)
        if dry:
            continue
        f = OUT / f"{name}_{y}.csv.gz"
        if f.exists():
            prev = pd.read_csv(f, index_col="ts_utc", parse_dates=["ts_utc"])
            part = part.combine_first(prev)
        with gzip.open(f, "wt") as fh:
            part.to_csv(fh, float_format="%.6g")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--history", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if not args.dry_run:
        OUT.mkdir(parents=True, exist_ok=True)
    failed = []
    for u in links("balance"):
        name = u.rsplit("/", 1)[-1]
        try:
            if name.lower().startswith("control-area-balance"):
                df = read_csv(get(u), utc=True); store("control_area_balance", df, args.dry_run)
            elif name.lower().startswith("ausgleichsenergie"):
                df = read_csv(get(u), utc=False); store("control_energy", df, args.dry_run)
            else:
                print(f"skip {name}"); continue
            if args.dry_run:
                print("   columns:", list(df.columns), flush=True)
        except Exception as e:
            print(f"FAILED {name}: {str(e)[:150]}", flush=True); failed.append(name)
    xl = [u for u in links("overview") if re.search(r"EnergieUebersichtCH-(\d{4})\.xlsx", u)]
    years = {int(re.search(r"(\d{4})\.xlsx", u).group(1)): u for u in xl}
    pick = sorted(years) if args.history else sorted(years)[-1:]
    if args.dry_run and not args.history:
        pick = sorted(years)[:1] + sorted(years)[-1:]
    print(f"xlsx years linked: {sorted(years)}; fetching {pick}", flush=True)
    for y in pick:
        try:
            df = read_xlsx(get(years[y]))
            store("energieuebersicht", df, args.dry_run)
            if args.dry_run:
                print("   columns:", list(df.columns), flush=True)
        except Exception as e:
            print(f"FAILED xlsx {y}: {str(e)[:150]}", flush=True); failed.append(f"xlsx {y}")
    if failed:
        print(f"::error::{len(failed)} files failed: {failed}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
