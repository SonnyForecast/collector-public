#!/usr/bin/env python3
"""NOAA GFS forecast history at the weather points of the spot forecast, from dynamical.org's cloud-optimised archive
(Zarr, init times from May 2021, hourly steps to 120 h; NOAA NWS NCEP GFS data processed by dynamical.org, CC BY 4.0).

Real archived forecasts with their lead times, so models can be trained point-in-time on years before the Open-Meteo
lead-time archive starts (2024). Kept: the 00 UTC run of each day (available about 04:00 UTC, before the 07:00 Swiss
issue of the next day's forecast), lead times 0-72 h, hourly.

  python collect_gfs_history.py inspect                 # print dimensions, variables, chunks (first run)
  python collect_gfs_history.py history [--start 2021-05-01] [--end yyyy-mm-dd]
  python collect_gfs_history.py grid [--start ...] [--end ...]   # every 0.25 deg land cell, see grid() below
        -> $DATA_ROOT/data/weather_fc/history_gfs/<point>.csv.gz
           columns: init_utc, lead_h, valid_utc, temp_c, wind100_ms, ghi_wm2, cloud_pct (where available)
           ghi_wm2 is stored as served: the running mean since the last 00/06/12/18 UTC reset, NOT an hourly value
           (lead n after a reset = mean over those n hours). Hourly mean of the hour ending at a lead:
           n*avg_n - (n-1)*avg_(n-1); spot-ensemble harness/data.py gfs_ghi_hourly() does this.
Resumable: 00 UTC runs already stored for all points are skipped (checked per run, not per month); stops after GFS_MAX_MIN minutes (default 300).
"""
import os
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
POINTS = DATA_HOME / "data" / "weather_fc" / "points.csv"
# env GFS_POINTS=ring (added 4 Dec 2026, multizone MW forecasts): the ring points of this repo (ring/points_ring.csv:
# NL, BE, PL, CZ, DK) instead of the 37 core points; same output folder (point names do not overlap). Default: core.
if os.environ.get("GFS_POINTS", "core") == "ring":
    POINTS = Path(__file__).resolve().parents[1] / "ring" / "points_ring.csv"
OUT = DATA_HOME / "data" / "weather_fc" / "history_gfs"
URL = "https://data.dynamical.org/noaa/gfs/forecast/latest.zarr?email=spot-forecast@users.noreply.github.com"
LEADS = np.arange(0, 73)                      # hours
MAX_MIN = float(os.environ.get("GFS_MAX_MIN", 300))
# dynamical.org variable names -> our columns (resolved against the dataset at run time)
WANT = {"temperature_2m": "temp_c",
        "wind_u_100m": "u100", "wind_v_100m": "v100",
        "downward_short_wave_radiation_flux_surface": "ghi_wm2",
        "total_cloud_cover_atmosphere": "cloud_pct"}


def open_ds(parallel=False):
    import xarray as xr
    # parallel: dask fetches the needed chunks concurrently (chunks are 1 run x 105 leads x 121 x 121 grid points)
    return xr.open_zarr(URL, chunks={} if parallel else None, decode_timedelta=True)


def inspect():
    ds = open_ds()
    print(ds)
    for v in list(ds.data_vars)[:80]:
        print(f"{v}: dims={ds[v].dims} chunks={ds[v].encoding.get('chunks')} units={ds[v].attrs.get('units')}")
    print("init_time", str(ds.init_time.values[0]), "..", str(ds.init_time.values[-1]), len(ds.init_time))
    print("lead_time", ds.lead_time.values[:5], "..", ds.lead_time.values[-1])


def history(start, end):
    import xarray as xr
    t0 = time.time()
    import dask
    dask.config.set(scheduler="threads", num_workers=16)
    ds = open_ds(parallel=True)
    have = {k: v for k, v in WANT.items() if k in ds.data_vars}
    missing = [k for k in WANT if k not in ds.data_vars]
    if missing:
        print("not in dataset (skipped):", missing, flush=True)
    pts = pd.read_csv(POINTS)
    OUT.mkdir(parents=True, exist_ok=True)
    lat = xr.DataArray(pts.lat.values, dims="point"); lon = xr.DataArray(pts.lon.values % 360 if float(ds.longitude.max()) > 180 else pts.lon.values, dims="point")
    lead = pd.to_timedelta(LEADS, unit="h")
    inits = pd.DatetimeIndex(ds.init_time.values)
    inits = inits[(inits.hour == 0) & (inits >= pd.Timestamp(start)) & (inits <= pd.Timestamp(end))]
    # Resume by init time, not by month: a month counted as done once any of its runs was stored, so the daily
    # append skipped the rest of the current month (history stopped at the 21 Nov 2026 00 UTC run).
    done = None                                # init times stored for every point
    for p in pts.point:
        f = OUT / f"{p}.csv.gz"
        s = set(pd.read_csv(f, usecols=["init_utc"]).init_utc) if f.exists() else set()
        done = s if done is None else done & s
    todo = inits[~inits.strftime("%Y-%m-%d %H:%M").isin(done or set())]
    print(f"{len(inits)} runs in range, {len(todo)} to fetch", flush=True)
    months = sorted({i.strftime("%Y-%m") for i in todo})
    for m in months:
        if time.time() - t0 > MAX_MIN * 60:
            print(f"time limit of {MAX_MIN} min reached; the rest next run", flush=True); break
        mi = todo[todo.strftime("%Y-%m") == m]
        t1 = time.time()
        for k in range(3):                     # transient HTTP errors (4 Dec 2026: payload cut off mid-backfill)
            try:
                sub = ds[list(have)].sel(init_time=mi, lead_time=lead).sel(latitude=lat, longitude=lon, method="nearest").load()
                break
            except Exception as e:
                if k == 2:
                    raise
                print(f"{m}: fetch failed ({type(e).__name__}), retry {k + 1}", flush=True); time.sleep(30 * (k + 1))
        frames = []
        for k, p in enumerate(pts.point):
            d = sub.isel(point=k).to_dataframe().reset_index()
            d = d.rename(columns=have)
            if "u100" in d and "v100" in d:
                d["wind100_ms"] = np.hypot(d.u100, d.v100)
            d["lead_h"] = (d.lead_time / pd.Timedelta(hours=1)).astype(int)
            d["init_utc"] = pd.to_datetime(d.init_time).dt.strftime("%Y-%m-%d %H:%M")
            d["valid_utc"] = (pd.to_datetime(d.init_time) + d.lead_time).dt.strftime("%Y-%m-%d %H:%M")
            cols = ["init_utc", "lead_h", "valid_utc"] + [c for c in ["temp_c", "wind100_ms", "ghi_wm2", "cloud_pct"] if c in d]
            frames.append((p, d[cols].round(2)))
        for p, d in frames:
            f = OUT / f"{p}.csv.gz"
            old = pd.read_csv(f) if f.exists() else None
            new = d if old is None else pd.concat([old, d]).drop_duplicates(["init_utc", "lead_h"], keep="last")
            new.sort_values(["init_utc", "lead_h"]).to_csv(f, index=False, compression={"method": "gzip", "mtime": 0})
        print(f"{m}: {len(mi)} runs x {len(pts)} points ({time.time() - t1:.0f} s)", flush=True)
    print(f"done ({time.time() - t0:.0f} s)")


# ---- grid mode (added 22 Dec 2026, own wind / solar / load forecasts for every zone) -------------------------------
# Every 0.25 deg land cell of the European countries in points/grid_cells_025.csv (cell centres on the GFS grid, made
# from Natural Earth 110m borders, public domain), 00 UTC runs, leads GRID_LEADS (default 22-72 h: the delivery day of
# the 00 UTC run of D-1 and of D-2), hourly. Same variables and units as the point history (ghi_wm2 stored as served:
# running mean since the last 6-hourly reset), plus wind10_ms. Output: one Parquet file per country and month,
#   $DATA_ROOT/data/weather_fc/history_gfs_grid/<yyyy-mm>/<CC>.parquet  (columns init_utc, lead_h, point, <vars>)
# Resumable per month: a month whose files all exist is skipped. Env GRID_AREAS = comma list of country codes
# (default all), GRID_MAX_MIN (default 300) time limit. Logs print counts and timings only.
GRID_CELLS = Path(__file__).resolve().parents[1] / "points" / "grid_cells_025.csv"
GRID_OUT = DATA_HOME / "data" / "weather_fc" / "history_gfs_grid"
GRID_WANT = dict(WANT, wind_u_10m="u10", wind_v_10m="v10")


def grid(start, end):
    import xarray as xr
    import dask
    t0 = time.time()
    dask.config.set(scheduler="threads", num_workers=16)
    lo, hi = (int(x) for x in os.environ.get("GRID_LEADS", "22-72").split("-"))
    max_min = float(os.environ.get("GRID_MAX_MIN", 300))
    cells = pd.read_csv(GRID_CELLS)
    areas = [a for a in os.environ.get("GRID_AREAS", "").split(",") if a]
    if areas:
        cells = cells[cells.area.isin(areas)]
    cells = cells.reset_index(drop=True)
    ds = open_ds(parallel=True)
    have = {k: v for k, v in GRID_WANT.items() if k in ds.data_vars}
    print(f"{len(cells)} cells in {cells.area.nunique()} areas, {len(have)} variables", flush=True)
    wrap = float(ds.longitude.max()) > 180
    lat = xr.DataArray(cells.lat.values, dims="point")
    lon = xr.DataArray(cells.lon.values % 360 if wrap else cells.lon.values, dims="point")
    lead = pd.to_timedelta(np.arange(lo, hi + 1), unit="h")
    inits = pd.DatetimeIndex(ds.init_time.values)
    inits = inits[(inits.hour == 0) & (inits >= pd.Timestamp(start)) & (inits <= pd.Timestamp(end))]
    today = pd.Timestamp.utcnow().strftime("%Y-%m")
    n_done = 0
    for m in sorted({i.strftime("%Y-%m") for i in inits}):
        files = {a: GRID_OUT / m / f"{a}.parquet" for a in cells.area.unique()}
        if m < today and all(f.exists() for f in files.values()):
            continue                           # finished month (the current month is refreshed every run)
        if time.time() - t0 > max_min * 60:
            print(f"time limit of {max_min} min reached; the rest next run", flush=True); break
        mi = inits[inits.strftime("%Y-%m") == m]
        t1 = time.time()
        for k in range(3):
            try:
                sub = ds[list(have)].sel(init_time=mi, lead_time=lead).sel(latitude=lat, longitude=lon, method="nearest").load()
                break
            except Exception as e:
                if k == 2:
                    raise
                print(f"{m}: fetch failed ({type(e).__name__}), retry {k + 1}", flush=True); time.sleep(30 * (k + 1))
        out = {}
        for c, v in have.items():
            out[v] = sub[c].transpose("init_time", "lead_time", "point").values.astype("float32")
        if "u100" in out and "v100" in out:
            out["wind100_ms"] = np.hypot(out.pop("u100"), out.pop("v100"))
        if "u10" in out and "v10" in out:
            out["wind10_ms"] = np.hypot(out.pop("u10"), out.pop("v10"))
        ni, nl, npt = len(mi), len(lead), len(cells)
        base = pd.DataFrame({"init_utc": np.repeat(mi.strftime("%Y-%m-%d %H:%M"), nl * npt),
                             "lead_h": np.tile(np.repeat(np.arange(lo, hi + 1), npt), ni),
                             "point": np.tile(cells.point.values, ni * nl)})
        for v, a in out.items():
            base[v] = np.round(a.reshape(-1), 1).astype("float32")
        area = np.tile(cells.area.values, ni * nl)
        (GRID_OUT / m).mkdir(parents=True, exist_ok=True)
        for a, f in files.items():
            base[area == a].to_parquet(f, index=False, compression="zstd")
        n_done += 1
        print(f"{m}: {ni} runs x {npt} cells ({time.time() - t1:.0f} s)", flush=True)
    print(f"done: {n_done} months ({time.time() - t0:.0f} s)")


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0] == "inspect":
        inspect()
    else:
        st = a[a.index("--start") + 1] if "--start" in a else "2021-05-01"
        en = a[a.index("--end") + 1] if "--end" in a else pd.Timestamp.today().strftime("%Y-%m-%d")
        grid(st, en) if a[0] == "grid" else history(st, en)
