#!/usr/bin/env python3
"""Hourly weather observations near the weather points, to score our weather forecasts (thread "Score our own weather
and load forecasts daily", 7 Dec 2026). CH first: MeteoSwiss SwissMetNet (OGD, CC BY 4.0, "Source: MeteoSwiss").

For every point of data/weather_fc/points.csv in area CH, the nearest SMN stations (<= 30 km) are read from the OGD
hourly files; the first one with air temperature AND global radiation is used, wind from the same station.

  data/obs/meteoswiss_hourly/<yyyy-mm>.csv.gz   (one file per UTC month, rows merged by time_utc + point)
     time_utc     MeteoSwiss' reference_timestamp (UTC), stored as published = END of the hourly interval (checked
                  on real data 7 Dec 2026: mean radiation of the last 30 days peaks at label 12 UTC at all 5 points,
                  solar noon ~11:25-11:40 UTC), so it lines up with the forecasts' "mean of the hour ending at t".
                  Every run prints that peak hour again.
     point, station, station_masl, dist_km
     temp_c       tre200h0  air temperature 2 m, hourly mean (deg C)
     ghi_wm2      gre000h0  global radiation, hourly mean (W/m2)
     wind10_ms    fkl010h0  wind speed scalar 10 m, hourly mean (m/s)
     gust10_ms    fkl010h1  gust peak (one second), hourly maximum (m/s); from 19 Dec 2026 (older files: refill with
                  --history, gaps are filled, values never overwritten)
     fetched_utc  when this row was fetched (first fetch of the row; re-fetches only fill gaps, never overwrite values)

    python collect_obs.py meteoswiss [--history] [--start 2024-01-01] [--dry-run]

--history also reads the yearly-decade historical files (from --start); without it only `_h_recent` (this year, updated
daily) and `_h_now` (today). --dry-run fetches and checks, prints counts only, writes nothing (used by the PR test).
Public repository: logs show counts, dates and station codes only.
"""
import argparse
import io
import math
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
POINTS = DATA_HOME / "data" / "weather_fc" / "points.csv"
OUT = DATA_HOME / "data" / "obs" / "meteoswiss_hourly"
OGD = "https://data.geo.admin.ch/ch.meteoschweiz.ogd-smn/"
PARAMS = {"tre200h0": "temp_c", "gre000h0": "ghi_wm2", "fkl010h0": "wind10_ms",
          "fkl010h1": "gust10_ms"}            # gust peak (1 s), hourly maximum, m/s; added 19 Dec 2026
MAX_KM = 30
S = requests.Session()
S.headers["User-Agent"] = "collector-public weather obs (github.com/SonnyForecast/collector-public)"


def get(url, tries=4):
    last = ""
    for i in range(tries):
        try:
            r = S.get(url, timeout=120)
            if r.status_code == 200:
                return r
            last = str(r.status_code)
            if r.status_code in (400, 403, 404):
                break
        except requests.RequestException as e:
            last = type(e).__name__
        time.sleep(10 * (i + 1))
    raise RuntimeError(f"gave up ({last})")


def km(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


def read_csv(content):
    x = pd.read_csv(io.BytesIO(content), sep=";", encoding="latin-1")
    x["time_utc"] = pd.to_datetime(x["reference_timestamp"], format="%d.%m.%Y %H:%M")
    return x


def station_hourly(abbr, history, start):
    a = abbr.lower()
    parts = ["h_recent", "h_now"]
    if history:
        y0 = pd.Timestamp(start).year
        parts = [f"h_historical_{d}-{d + 9}" for d in range(y0 // 10 * 10, datetime.now(timezone.utc).year + 1, 10)] + parts
    dfs = []
    for p in parts:
        try:
            dfs.append(read_csv(get(f"{OGD}{a}/ogd-smn_{a}_{p}.csv").content))
        except (RuntimeError, KeyError, ValueError):
            continue
    if not dfs:
        return None
    x = pd.concat(dfs)
    x = x[x.time_utc >= pd.Timestamp(start)].drop_duplicates("time_utc", keep="last")
    cols = {c: n for c, n in PARAMS.items() if c in x}
    if "tre200h0" not in cols or "gre000h0" not in cols:
        return None
    y = x[["time_utc", *cols]].rename(columns=cols)
    for n in cols.values():
        y[n] = pd.to_numeric(y[n], errors="coerce")
    return y


def meteoswiss(history, start, dry):
    st = read_csv_meta(get(f"{OGD}ogd-smn_meta_stations.csv").content)
    pts = pd.read_csv(POINTS)
    pts = pts[pts.area == "CH"]
    rows = []
    for p in pts.itertuples():
        st["d"] = [km(p.lat, p.lon, la, lo) for la, lo in zip(st.station_coordinates_wgs84_lat, st.station_coordinates_wgs84_lon)]
        for s in st[st.d <= MAX_KM].sort_values("d").itertuples():
            y = station_hourly(s.station_abbr, history, start)
            if y is None or y.temp_c.notna().sum() == 0 or y.ghi_wm2.notna().sum() == 0:
                continue
            y.insert(1, "point", p.point)
            y.insert(2, "station", s.station_abbr)
            y.insert(3, "station_masl", s.station_height_masl)
            y.insert(4, "dist_km", round(s.d, 1))
            rows.append(y)
            print(f"  {p.point}: station {s.station_abbr} ({s.d:.1f} km, {s.station_height_masl:.0f} m), {len(y)} hours, "
                  f"{y.time_utc.min():%Y-%m-%d} .. {y.time_utc.max():%Y-%m-%d %H:%M}", flush=True)
            break
        else:
            print(f"  {p.point}: no SMN station with temperature and radiation within {MAX_KM} km")
    if not rows:
        print("::error::no observations fetched"); return 1
    obs = pd.concat(rows)
    # interval check on real data: hour label of the highest mean radiation over the last 30 days (Zurich ~11 UTC)
    r = obs[obs.time_utc >= obs.time_utc.max() - pd.Timedelta(days=30)]
    print("  hour (UTC label) of max mean radiation per point:",
          r.groupby(["point", r.time_utc.dt.hour]).ghi_wm2.mean().groupby(level=0).idxmax().map(lambda t: t[1]).to_dict())
    print(f"  rows {len(obs)}, missing share temp {obs.temp_c.isna().mean():.3f} ghi {obs.ghi_wm2.isna().mean():.3f} "
          f"wind {obs.wind10_ms.isna().mean():.3f}")
    if dry:
        print("dry run: nothing written"); return 0
    obs["fetched_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    OUT.mkdir(parents=True, exist_ok=True)
    for m, g in obs.groupby(obs.time_utc.dt.strftime("%Y-%m")):
        f = OUT / f"{m}.csv.gz"
        g = g.assign(time_utc=g.time_utc.dt.strftime("%Y-%m-%d %H:%M"))
        if f.exists():                       # first-seen kept; new rows and filled gaps added
            old = pd.read_csv(f)
            k = ["time_utc", "point"]
            both = old.merge(g, on=k, how="outer", suffixes=("", "_new"))
            for c in ["station", "station_masl", "dist_km", *PARAMS.values(), "fetched_utc"]:
                if f"{c}_new" not in both:                          # column new in this version (gust10_ms)
                    continue
                fill = both[c].isna() & both[f"{c}_new"].notna()     # fetched_utc: first fetch of the row kept
                both.loc[fill, c] = both.loc[fill, f"{c}_new"]
            g = both[list(old.columns) + [c for c in g.columns if c not in old.columns]]
        g.sort_values(["time_utc", "point"]).to_csv(f, index=False, compression={"method": "gzip", "mtime": 0})
        print(f"  wrote {f.relative_to(DATA_HOME)}: {len(g)} rows")
    return 0


def read_csv_meta(content):
    return pd.read_csv(io.BytesIO(content), sep=";", encoding="latin-1")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("part", choices=["meteoswiss"])
    ap.add_argument("--history", action="store_true")
    ap.add_argument("--start", default="")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    start = a.start or (str(pd.Timestamp.now(tz="UTC").normalize().tz_localize(None) - pd.Timedelta(days=10))[:10]
                        if not a.history else "2024-01-01")
    sys.exit(meteoswiss(a.history, start, a.dry_run))


if __name__ == "__main__":
    main()
