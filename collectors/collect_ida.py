#!/usr/bin/env python3
"""15-min intraday-auction prices (spot-ensemble task 17: 15-min shape history before CH / SDAC cleared in 15 min).

Sources (research use; licences in the project doc claude/data-licences.md):
  ec : Energy-Charts website chart data, DE 15-min price chart (data from EPEX SPOT via Energy-Charts):
       `call15` = EPEX intraday opening auction, 15-min, 15:00 D-1 (DE-AT-LU / DE-LU, Dec 2014 - Jun 2024),
       `ida1` / `ida2` / `ida3` = pan-European SIDC intraday auctions (from 13 Jun 2024; IDA3 covers 12-24 h only).
       -> DATA_ROOT/data/ida/ec/DE-LU_<year>.csv.gz
  np : Nord Pool data portal, SIDC intraday auctions IDA1-3 for NL, BE, AT, FR, GER (= DE-LU), from 13 Jun 2024.
       -> DATA_ROOT/data/ida/nordpool/<zone>_<year>.csv.gz
Columns: ts_utc (start of the quarter, ISO UTC) + price columns (EUR/MWh). A run merges into the stored files (newer
values win). data/ida/sources.json keeps each source's attribution text as served.

  python collect_ida.py                         # both sources, last 21 days (daily schedule)
  python collect_ida.py ec --from 2014-12-01    # backfill
  python collect_ida.py np --from 2024-06-10 --to 2024-07-01
  python collect_ida.py --dry ...               # print structure / counts only, write nothing
Logs print counts, date ranges and status only (public repo).
"""
import argparse
import json
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "ida"
UA = {"User-Agent": "hpfc-data-archiver/0.1 (personal research)"}
EC_URL = "https://www.energy-charts.info/charts/price_spot_market/data/de/week_15min_{y}_{w:02d}.json"
NP_URL = "https://dataportal-api.nordpoolgroup.com/api/DayAheadPrices"
NP_AREAS = {"NL": "NL", "BE": "BE", "AT": "AT", "FR": "FR", "GER": "DE-LU"}
NP_MARKETS = {"ida1": "SIDC_IntradayAuction1", "ida2": "SIDC_IntradayAuction2", "ida3": "SIDC_IntradayAuction3"}
IDA_START = date(2024, 6, 13)


def get(url, params=None, tries=6, ok404=False):
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=60)
        except requests.RequestException as e:
            print("  retry", type(e).__name__); time.sleep(5 * (i + 1)); continue
        if r.status_code == 200:
            return r
        if r.status_code in (204, 404) and ok404:
            return None
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(10 * (i + 1)); continue
        print("  HTTP", r.status_code); return None
    print("  gave up"); return None


def _name(n):
    if isinstance(n, list):
        n = " ".join(str(x.get("en", x)) if isinstance(x, dict) else str(x) for x in n)
    elif isinstance(n, dict):
        n = n.get("en") or " ".join(map(str, n.values()))
    return str(n)


def _col(name):
    s = name.lower()
    if "intraday auction" not in s and "intraday auktion" not in s:
        return None
    for k in ("ida1", "ida2", "ida3"):
        if k in s:
            return k
    if "15 minutes call" in s or "15 minuten call" in s or "15 minutes" in s:
        return "call15"
    return None


def _ts(xs):
    """Energy-Charts x-axis: unix ms (or s). Returns UTC timestamps."""
    x = pd.Series(xs)
    if pd.api.types.is_numeric_dtype(x):
        unit = "ms" if x.abs().max() > 1e11 else "s"
        return pd.to_datetime(x, unit=unit, utc=True)
    return pd.to_datetime(x, utc=True)


def ec(d0, d1, dry=False):
    frames, meta = [], set()
    weeks = set()
    d = d0 - timedelta(days=7)
    while d <= d1 + timedelta(days=7):
        y, w, _ = d.isocalendar()
        weeks.add((y, w)); d += timedelta(days=7)
    # Energy-Charts numbers weeks per calendar year; ask both the ISO and the calendar-year label at year ends
    for y, w in sorted(list(weeks)):
        if w == 1:
            weeks.add((y - 1, 53))
        if w >= 52:
            weeks.add((y + 1, 0)); weeks.add((y + 1, 1))
    got = 0
    for y, w in sorted(weeks):
        r = get(EC_URL.format(y=y, w=w), ok404=True)
        if r is None:
            continue
        items = [it for it in r.json() if isinstance(it, dict)]
        xs = next((it["xAxisValues"] for it in items if it.get("xAxisValues")), None)
        if xs is None:
            print("  EC", y, w, "no x-axis"); continue
        t = _ts(xs)
        cols = {}
        for it in items:
            c = _col(_name(it.get("name")))
            if c and isinstance(it.get("data"), list) and len(it["data"]) == len(t):
                cols[c] = pd.to_numeric(pd.Series(it["data"]), errors="coerce").values
                if it.get("datasource"):
                    meta.add(_name(it["datasource"]))
        if dry and got == 0:
            print("  EC structure: x-axis type", type(xs[0]).__name__, "n", len(xs), "first", t.iloc[0],
                  "cols", sorted(cols), "step min", (t.diff().dt.total_seconds().dropna() / 60).value_counts().to_dict())
        if cols:
            got += 1
            frames.append(pd.DataFrame(cols, index=pd.DatetimeIndex(t, name="ts_utc")))
        time.sleep(0.3)
    if not frames:
        print("EC: nothing"); return
    df = pd.concat(frames)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df = df[(df.index >= pd.Timestamp(d0, tz="UTC") - pd.Timedelta(hours=2)) &
            (df.index < pd.Timestamp(d1 + timedelta(days=1), tz="UTC"))]
    df = df.dropna(how="all")
    print(f"EC DE-LU: {got} weeks, {len(df)} quarters {df.index.min()} .. {df.index.max()}; non-null "
          + ", ".join(f"{c} {df[c].notna().sum()}" for c in df.columns))
    _write(df, OUT / "ec", "DE-LU", dry)
    _meta("energy_charts_de_15min", sorted(meta), dry)


def np_(d0, d1, dry=False):
    d0 = max(d0, IDA_START)
    rows = {z: {} for z in NP_AREAS.values()}
    shown = False
    days = 0
    d = d0
    while d <= d1:
        for col, mk in NP_MARKETS.items():
            r = get(NP_URL, {"date": d.isoformat(), "market": mk, "deliveryArea": ",".join(NP_AREAS),
                             "currency": "EUR"}, ok404=True)
            if r is None or not r.content:
                continue
            j = r.json()
            ents = j.get("multiAreaEntries") or []
            if dry and not shown and ents:
                e = ents[0]
                print("  NP structure: top", sorted(j)[:12], "entry keys", sorted(e), "areas",
                      sorted((e.get("entryPerArea") or {}).keys()), "n", len(ents))
                shown = True
            for e in ents:
                t = pd.Timestamp(e["deliveryStart"]).tz_convert("UTC") if pd.Timestamp(e["deliveryStart"]).tzinfo \
                    else pd.Timestamp(e["deliveryStart"], tz="UTC")
                for a, v in (e.get("entryPerArea") or {}).items():
                    z = NP_AREAS.get(a)
                    if z is not None and v is not None:
                        rows[z].setdefault(t, {})[col] = float(v)
            time.sleep(0.25)
        days += 1
        if days % 60 == 0:
            print("  NP", d, "done")
        d += timedelta(days=1)
    for z, rr in rows.items():
        if not rr:
            print("NP", z, "nothing"); continue
        df = pd.DataFrame.from_dict(rr, orient="index").sort_index()
        df.index = pd.DatetimeIndex(df.index, name="ts_utc")
        print(f"NP {z}: {len(df)} quarters {df.index.min()} .. {df.index.max()}; non-null "
              + ", ".join(f"{c} {df[c].notna().sum()}" for c in sorted(df.columns)))
        _write(df, OUT / "nordpool", z, dry)
    _meta("nordpool_dataportal", ["Nord Pool data portal (dataportal-api.nordpoolgroup.com), SIDC intraday auctions "
                                  "IDA1-3; research use, terms of the Nord Pool website"], dry)


def _write(df, folder, zone, dry):
    if dry:
        return
    folder.mkdir(parents=True, exist_ok=True)
    for y, part in df.groupby(df.index.year):
        f = folder / f"{zone}_{y}.csv.gz"
        if f.exists():
            old = pd.read_csv(f, index_col="ts_utc", parse_dates=["ts_utc"])
            old.index = pd.DatetimeIndex(old.index).tz_convert("UTC") if old.index.tz else old.index.tz_localize("UTC")
            part = part.combine_first(old)          # new non-null values win
        part = part.sort_index()
        out = part.copy()
        out.index = out.index.strftime("%Y-%m-%dT%H:%M:%SZ")
        out.index.name = "ts_utc"
        out.round(3).to_csv(f, compression={"method": "gzip", "mtime": 0})
        print(f"  wrote {f.relative_to(DATA_HOME)}: {len(part)} rows")


def _meta(key, texts, dry):
    if dry:
        print("  meta", key, "|", " ; ".join(texts)[:300]); return
    f = OUT / "sources.json"
    m = json.loads(f.read_text()) if f.exists() else {}
    m[key] = {"attribution": texts, "checked": date.today().isoformat()}
    OUT.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(m, indent=1, ensure_ascii=False), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("parts", nargs="*", default=["ec", "np"])
    ap.add_argument("--from", dest="d0")
    ap.add_argument("--to", dest="d1")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    d1 = date.fromisoformat(a.d1) if a.d1 else date.today() + timedelta(days=1)
    d0 = date.fromisoformat(a.d0) if a.d0 else d1 - timedelta(days=21)
    rc = 0
    for p in a.parts:
        try:
            {"ec": ec, "np": np_}[p](d0, d1, a.dry)
        except Exception as e:  # noqa: BLE001
            print(f"::error::{p} failed: {type(e).__name__}: {str(e)[:200]}"); rc = 1
    sys.exit(rc)


if __name__ == "__main__":
    main()
