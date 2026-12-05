#!/usr/bin/env python3
"""River discharge and water levels that matter for power: hydro (run-of-river), cooling water of nuclear and thermal
plants, and Rhine shipping of coal / oil (low water at Kaub raises freight costs and can limit coal plants).

Two free sources (29 Nov 2026, scarcity chat):
  1. GloFAS river discharge via the Open-Meteo Flood API (Copernicus CEMS GloFAS v4, ~5 km grid; free tier,
     non-commercial; CC BY 4.0 upstream): daily m3/s from 2015 at fixed points, plus each day's forecast (30 days)
     archived with its issue date so later tests can use only what was known.
       data/rivers/glofas_discharge_daily.csv        date, one column per point (reanalysis + latest values)
       data/rivers/glofas_forecast_archive.csv       issue_date, date, point, discharge_m3s (appended daily)
  2. Pegelonline (WSV, German federal waterways; free, DL-DE Zero 2.0): water level W (cm) at Rhine gauges.
     The API serves only the last ~31 days, so history starts with this archive (append, keep old values).
       data/rivers/pegelonline_w_daily.csv           date, gauge, w_cm_mean, w_cm_min, n
GloFAS points are snapped to the nearest model cell; check the long-term mean of each column against the station
before use (a wrong cell shows up as a mean far from the river's).

    python collect_rivers.py                  # daily: GloFAS last 120 days + forecast archive, Pegelonline 31 days
    python collect_rivers.py --history        # GloFAS 2015-01-01 .. today
    python collect_rivers.py --snap           # (5 Dec 2026) find each point's main-river cell, then its history

Cell snapping (--snap, added 5 Dec 2026, multizone river tests): the fixed coordinates above land on side cells for
most big rivers (Rhine, Danube, Rhône at Bugey / Tricastin, Garonne, Meuse, Po, Ticino: long-term means of 0–3 m3/s).
--snap searches the 7 x 7 GloFAS cells (0.05°) around each point and keeps the one whose 2023 mean discharge is closest
(log scale) to the station's known long-term mean (EXPECTED below), writes the choice to data/rivers/glofas_cells.csv
and that cell's history 2015 → today to glofas_discharge_daily_snapped.csv. Once glofas_cells.csv exists, the daily run
also updates the snapped file and archives the snapped forecasts (glofas_forecast_archive_snapped.csv). The original
files and their points are unchanged. Logs print the chosen cell offsets only.
"""
import argparse
import os
import time
import urllib.parse
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "rivers"
FLOOD = "https://flood-api.open-meteo.com/v1/flood"
POINTS = {   # name: (lat, lon) — why it matters
    "rhine_basel": (47.56, 7.60),          # Swiss run-of-river (Rhine below Aare)
    "aare_brugg": (47.48, 8.21),           # Beznau / Gösgen / Leibstadt cooling, Aare run-of-river
    "rhine_maxau": (49.04, 8.31),          # Upper Rhine
    "rhine_kaub": (50.09, 7.77),           # Rhine shipping bottleneck (coal / oil to southern Germany and CH)
    "rhine_koeln": (50.94, 6.96),
    "inn_passau": (48.57, 13.47),          # Austrian / Bavarian run-of-river
    "danube_vienna": (48.25, 16.40),       # Austrian Danube run-of-river
    "rhone_chancy": (46.15, 5.97),         # Rhône leaving Switzerland
    "rhone_bugey": (45.80, 5.27),          # Bugey nuclear cooling
    "rhone_tricastin": (44.33, 4.73),      # Tricastin / Cruas nuclear cooling
    "loire_chinon": (47.23, 0.17),         # Loire nuclear cooling (Chinon, St-Laurent, Dampierre upstream)
    "garonne_golfech": (44.11, 0.85),      # Golfech nuclear cooling
    "moselle_cattenom": (49.41, 6.22),     # Cattenom nuclear cooling
    "meuse_chooz": (50.09, 4.79),          # Chooz nuclear cooling
    "po_piacenza": (45.05, 9.70),          # Italian thermal cooling and hydro
    "ticino_bellinzona": (46.19, 9.02),    # Swiss Ticino hydro
}
EXPECTED = {   # long-term mean discharge at the station, m3/s (published gauge statistics, rounded)
    "rhine_basel": 1050, "aare_brugg": 310, "rhine_maxau": 1260, "rhine_kaub": 1650, "rhine_koeln": 2100,
    "inn_passau": 730, "danube_vienna": 1900, "rhone_chancy": 340, "rhone_bugey": 450, "rhone_tricastin": 1500,
    "loire_chinon": 400, "garonne_golfech": 400, "moselle_cattenom": 120, "meuse_chooz": 140, "po_piacenza": 950,
    "ticino_bellinzona": 70}
GAUGES = ["KAUB", "MAXAU", "KÖLN", "DUISBURG-RUHRORT", "MANNHEIM", "BINGEN"]


def _get(params, tries=6):
    last = ""
    for i in range(tries):
        try:
            r = requests.get(FLOOD, params=params, timeout=240)
            if r.status_code == 200:
                return r.json()
            last = str(r.status_code)
        except requests.RequestException as e:
            last = type(e).__name__
        time.sleep(20 * (i + 1))
    raise RuntimeError(f"Open-Meteo flood API: gave up ({last})")


def snap():
    """Move each point to the GloFAS cell (within +-3 cells) whose discharge is closest to the station's mean.
    One request per point with all 49 candidate cells and a 14-day window keeps it to ~800 weighted API calls
    (the free API counts each location and each 2 weeks as one call; 10,000 a day)."""
    import numpy as np
    rows = []
    for n, (lat, lon) in POINTS.items():
        cand = [(round(lat + 0.05 * i, 3), round(lon + 0.05 * k, 3), i, k) for i in range(-3, 4) for k in range(-3, 4)]
        try:
            j = _get({"latitude": ",".join(str(c[0]) for c in cand), "longitude": ",".join(str(c[1]) for c in cand),
                      "daily": "river_discharge", "start_date": "2023-11-01", "end_date": "2023-11-14"}, tries=4)
        except Exception as e:
            print("  snap", n, "FAILED", type(e).__name__, flush=True); continue
        j = j if isinstance(j, list) else [j]
        best = None
        for c, r in zip(cand, j):
            m = float(np.nanmean(np.array(r["daily"]["river_discharge"], dtype=float)))
            if not m > 0:
                continue
            score = abs(np.log(m / EXPECTED[n]))
            if best is None or score < best[0]:
                best = (score, c[0], c[1], c[2], c[3])
        time.sleep(8)
        if best is None:
            print("  snap", n, "no cell found", flush=True); continue
        rows.append({"point": n, "lat": best[1], "lon": best[2], "d_lat_cells": best[3], "d_lon_cells": best[4],
                     "within_factor_2": bool(best[0] < np.log(2))})
        print("  snap", n, "offset", best[3], best[4], "within x2 of station mean:", best[0] < np.log(2), flush=True)
    c = pd.DataFrame(rows)
    c.to_csv(OUT / "glofas_cells.csv", index=False)
    return c


def snapped_points():
    f = OUT / "glofas_cells.csv"
    if not f.exists():
        return None
    c = pd.read_csv(f)
    return {r.point: (r.lat, r.lon) for r in c.itertuples()}


def glofas(start, end, forecast_days=0, points=None):
    """One request per point (all points at once times out on long periods)."""
    cols = {}
    for n, (lat, lon) in (points or POINTS).items():
        p = {"latitude": lat, "longitude": lon, "daily": "river_discharge"}
        if forecast_days:
            p.update(past_days=0, forecast_days=forecast_days)
        else:
            p.update(start_date=start.isoformat(), end_date=end.isoformat())
        try:
            j = _get(p)
        except Exception as e:
            print("  FAILED glofas", n, e); continue
        cols[n] = pd.Series(j["daily"]["river_discharge"], index=pd.to_datetime(j["daily"]["time"]), dtype=float)
        time.sleep(max(1, len(cols[n]) / 14 * 0.12))   # stay under the free API's 600 weighted calls a minute
    df = pd.DataFrame(cols); df.index.name = "date"
    return df


def pegelonline():
    rows = []
    for g in GAUGES:
        url = ("https://www.pegelonline.wsv.de/webservices/rest-api/v2/stations/"
               + urllib.parse.quote(g) + "/W/measurements.json?start=P31D")
        try:
            r = requests.get(url, timeout=60); r.raise_for_status()
            m = pd.DataFrame(r.json())
        except Exception as e:
            print("  FAILED pegelonline", g, str(e)[:120]); continue
        if m.empty:
            continue
        t = pd.to_datetime(m.timestamp, utc=True).dt.tz_convert("Europe/Berlin")
        m["date"] = t.dt.date
        d = m.groupby("date").value.agg(["mean", "min", "count"]).reset_index()
        d.columns = ["date", "w_cm_mean", "w_cm_min", "n"]; d["gauge"] = g
        rows.append(d[d.n >= 90])           # complete days only (15-min values: 96 a day)
        time.sleep(1)
    return pd.concat(rows) if rows else pd.DataFrame()


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--history", action="store_true")
    ap.add_argument("--snap", action="store_true"); a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    today = date.today()
    if a.snap:
        snap()
    sp = snapped_points()
    if sp:
        fs = OUT / "glofas_discharge_daily_snapped.csv"
        s0 = date(2015, 1, 1) if a.snap or not fs.exists() else today - timedelta(days=120)
        parts, s = [], s0
        while s <= today:
            e = min(today, date(s.year + 2, 12, 31)); parts.append(glofas(s, e, points=sp)); s = e + timedelta(days=1)
            time.sleep(2)
        d = pd.concat(parts)
        if fs.exists() and not a.snap:
            d = d.combine_first(pd.read_csv(fs, index_col="date", parse_dates=["date"]))
        d.round(2).to_csv(fs)
        print("glofas snapped", d.index.min().date(), d.index.max().date(), d.shape, flush=True)
        fc = glofas(None, None, forecast_days=30, points=sp).stack().rename("discharge_m3s").reset_index()
        fc.columns = ["date", "point", "discharge_m3s"]; fc.insert(0, "issue_date", today.isoformat())
        fa = OUT / "glofas_forecast_archive_snapped.csv"
        if fa.exists():
            old = pd.read_csv(fa); fc = pd.concat([old[old.issue_date != today.isoformat()], fc])
        fc.round(2).to_csv(fa, index=False)
        print("glofas snapped forecast archive", fc.issue_date.nunique(), "issues")
        if a.snap:
            return 0
    f = OUT / "glofas_discharge_daily.csv"
    start = date(2015, 1, 1) if a.history or not f.exists() else today - timedelta(days=120)
    parts = []
    s = start
    while s <= today:                       # chunks of ~2 years keep each answer small
        e = min(today, date(s.year + 2, 12, 31)); parts.append(glofas(s, e)); s = e + timedelta(days=1); time.sleep(2)
    df = pd.concat(parts)
    if f.exists():
        prev = pd.read_csv(f, index_col="date", parse_dates=["date"])
        df = df.combine_first(prev)
    df.round(2).to_csv(f)
    print("glofas daily", df.index.min().date(), df.index.max().date(), df.shape, "means:",
          df.mean().round(0).astype(int).to_dict())
    fc = glofas(None, None, forecast_days=30).stack().rename("discharge_m3s").reset_index()
    fc.columns = ["date", "point", "discharge_m3s"]; fc.insert(0, "issue_date", today.isoformat())
    fa = OUT / "glofas_forecast_archive.csv"
    if fa.exists():
        old = pd.read_csv(fa); fc = pd.concat([old[old.issue_date != today.isoformat()], fc])
    fc.round(2).to_csv(fa, index=False)
    print("glofas forecast archive", fc.issue_date.nunique(), "issues")
    pg = pegelonline()
    fp = OUT / "pegelonline_w_daily.csv"
    if len(pg):
        pg["date"] = pg.date.astype(str)
        if fp.exists():
            old = pd.read_csv(fp); pg = pd.concat([old, pg]).drop_duplicates(["date", "gauge"], keep="last")
        pg.sort_values(["gauge", "date"]).round(1).to_csv(fp, index=False)
        print("pegelonline", pg.gauge.nunique(), "gauges,", pg.date.min(), "..", pg.date.max())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
