#!/usr/bin/env python3
"""ECMWF IFS ENS forecast history from dynamical.org ("ecmwf-ifs-ens-forecast-15-day-0-25-degree": 00 UTC inits from
15 Oct 2020, 51 members, 0.25°, 3-hourly to 144 h). Attribution (CC BY 4.0 + ECMWF Terms of Use): "ECMWF IFS ENS
forecast data processed by dynamical.org from ECMWF Open Data".

Point-in-time weather for training before the Open-Meteo lead-time archive (2024) and the forecast spread. Per 00 UTC
run, leads 0-96 h (3-hourly), stored in HPFC-data under data/weather_fc/history_ens/:

  points/<point>/<yyyy-mm>.csv.gz    the 37 points of points.csv (nearest cell): control, member mean and sd of
                           wind100_ms, ghi_wm2, temp_c; control and mean of precip_mmh
  regions/<region>/<yyyy-mm>.csv.gz  area averages over the grid cells of a region (cos-latitude weights; uniform within the
                           region in this version, capacity weights later): for each member the region value of
                           wind_cf (power curve of the 100 m wind, cut-in 3 m/s, rated 12 m/s, as spot_fc),
                           ghi_wm2, temp_c, precip_mmh; stored as control, mean, sd, p10, p90 over the 51 members
  columns: init_utc, lead_h, valid_utc, <var>_<stat>. ghi is the mean flux over the 3 h ending at valid_utc,
  precipitation the mean rate over the same 3 h (kg m-2 s-1 -> mm/h).

  python collect_ecmwf_ens_history.py inspect
  python collect_ecmwf_ens_history.py history [--start 2020-10-15] [--end yyyy-mm-dd] [--set core|ring]
  --set ring: ring/points_ring.csv + DK1/DK2/PL_N/offshore regions -> data/weather_fc/history_ens_ring/
  --set cap (2 Dec 2026, Sheet task 20): capacity-weighted areas, no points -> data/weather_fc/history_ens_cap/
             regions DE_WINDCAP, DE_PVCAP, FR_WINDCAP, FR_PVCAP, CH_PVCAP: cells weighted by the installed capacity
             in operation on 1 Jan of the init's year (data/weather_fc/capacity_grid/, collect_capacity_grid.py), so
             the weights are point-in-time; same columns as regions/ (wind_cf for the wind areas, ghi for PV)
  --set members / members_cap (5 Dec 2026, weather-ensemble price member): every one of the 51 members, not only the
             statistics, for the regions a price model reads, leads 21-72 h only (the D+1 delivery day from the 00 UTC
             runs of D-2 and D-1) -> data/weather_fc/history_ens_members/regions/<region>/<yyyy-mm>.csv.gz, columns
             init_utc, lead_h, valid_utc, member (0 = control), wind_cf (4 decimals), ghi_wm2 (1), temp_c (2).
             members: DE, FR, AT, CH, IT_N, CH_ALPS, DE_OFF_NORTH; members_cap: DE_WINDCAP, DE_PVCAP, FR_WINDCAP,
             FR_PVCAP, CH_PVCAP (same capacity weights as --set cap).
  --set grid (22 Dec 2026): every 0.25 deg land cell of points/grid_cells_025.csv inside the box, leads 21-72 h,
             member mean and sd of wind100_ms, ghi_wm2, temp_c -> data/weather_fc/history_ens_grid/<yyyy-mm>/<CC>.parquet
  --set long (7 Dec 2026, Open-Meteo swap of the HPFC spot forecast D+2..D+7): the 37 points only, leads 45-198 h
             (3-hourly to 144 h, then 6-hourly; ghi after 144 h is the mean flux over the 6 h ending at valid_utc),
             same columns as points/ -> data/weather_fc/history_ens_long/points/<point>/<yyyy-mm>.csv.gz.
  --set gust (19 Dec 2026, gust test): 10 m wind gust (dataset variable wind_gust_10m) at the 37 points of points.csv
             AND this repo's points/extra_points.csv (all of Europe, nearest cell, no box), leads 0-96 h ->
             data/weather_fc/history_ens_gust/points/<point>/<yyyy-mm>.csv.gz, columns init_utc, lead_h, valid_utc,
             gust10_ms_ctl, gust10_ms_mean, gust10_ms_sd, gust10_ms_p90 (over the 51 members). Point reads only.
One file per init month, so the daily update rewrites only the current month (keeps the data repo's history small).
Resumable by month (months stored for every point and region are skipped); stops after ENS_MAX_MIN minutes.
"""
import argparse
import os
import time
from pathlib import Path

import numpy as np
import pandas as pd

DATASET = "ecmwf-ifs-ens-forecast-15-day-0-25-degree"
DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
POINTS = DATA_HOME / "data" / "weather_fc" / "points.csv"
OUT = DATA_HOME / "data" / "weather_fc" / "history_ens"
BOX = dict(lat=(58.0, 36.0), lon=(-6.0, 25.0))     # DE/FR/IT/AT/CH + BE/NL/DK/PL/CZ and the North Sea / Baltic
LEADS = pd.to_timedelta(np.arange(0, 97, 3), unit="h")
MAX_MIN = float(os.environ.get("ENS_MAX_MIN", 300))
VARS = {"wind_u_100m": "u", "wind_v_100m": "v", "downward_short_wave_radiation_flux_surface": "ghi",
        "temperature_2m": "temp", "precipitation_surface": "pr"}
COUNTRIES = {"DE": "Germany", "FR": "France", "IT": "Italy", "AT": "Austria", "CH": "Switzerland",
             "BE": "Belgium", "NL": "Netherlands", "DK": "Denmark", "PL": "Poland", "CZ": "Czechia"}
# boxes on top of the country masks: IT-North bidding zone (≈ north of 43.8° N), Swiss Alps (CH south of 46.85° N:
# Valais, Ticino, Graubünden; hydro), German offshore wind (sea cells only)
SUBREGIONS = {"IT_N": ("IT", (43.8, 48.0), (6.0, 14.0)), "CH_ALPS": ("CH", (45.7, 46.85), (5.9, 10.6))}
SEA = {"DE_OFF_NORTH": ((53.6, 55.6), (5.5, 8.6)), "DE_OFF_BALTIC": ((54.2, 55.0), (12.0, 14.6))}

# --set ring (1 Dec 2026): north-western ring zones NL, BE, DK1, DK2, PL, CZ. Own points file (in this repo, the
# list is configuration, not data) and own output folder, so the 37 core points, the 14 regions and the live runs are
# untouched. The country regions NL/BE/DK/PL/CZ already exist in the core set; the ring adds the bidding-zone split
# of Denmark (DK1 = Jutland + Funen, west of the Great Belt ~10.95° E; DK2 = Zealand, Lolland-Falster, Bornholm),
# northern Poland (most PL wind) and the offshore areas (sea cells only).
SETS = {
    "core": dict(points=None, out="history_ens", countries=None, sub=None, sea=None),
    "ring": dict(points=Path(__file__).resolve().parent.parent / "ring" / "points_ring.csv", out="history_ens_ring",
                 countries={"DK": "Denmark", "PL": "Poland"},
                 sub={"DK1": ("DK", (54.5, 57.8), (8.0, 10.95)), "DK2": ("DK", (54.5, 56.2), (10.95, 15.3)),
                      "PL_N": ("PL", (53.0, 55.0), (14.0, 24.2))},
                 sea={"NL_OFF": ((51.8, 54.2), (2.8, 6.4)), "BE_OFF": ((51.3, 51.75), (2.3, 3.3)),
                      "DK_OFF_NORTHSEA": ((55.3, 56.7), (6.5, 8.1)), "DK_OFF_BALTIC": ((54.6, 55.2), (11.8, 12.8)),
                      "PL_OFF": ((54.6, 55.3), (16.0, 19.0))}),
    "members": dict(points=None, out="history_ens_members", members=True,
                    countries={"DE": "Germany", "FR": "France", "AT": "Austria", "CH": "Switzerland", "IT": "Italy"},
                    sub={"IT_N": ("IT", (43.8, 48.0), (6.0, 14.0)), "CH_ALPS": ("CH", (45.7, 46.85), (5.9, 10.6))},
                    sea={"DE_OFF_NORTH": ((53.6, 55.6), (5.5, 8.6))}, keep={"DE", "FR", "AT", "CH"}),
    "members_cap": dict(points=None, out="history_ens_members", members=True, countries={}, sub={}, sea={},
                        cap={"DE_WINDCAP": ("DE", "wind"), "DE_PVCAP": ("DE", "pv"), "FR_WINDCAP": ("FR", "wind"),
                             "FR_PVCAP": ("FR", "pv"), "CH_PVCAP": ("CH", "pv")}),
    "long": dict(points=POINTS, out="history_ens_long", countries={}, sub={}, sea={},
                 leads=pd.to_timedelta(np.r_[np.arange(45, 145, 3), np.arange(150, 199, 6)], unit="h")),
    "gust": dict(points=POINTS, out="history_ens_gust", countries={}, sub={}, sea={}, gust=True),
    # --set grid (22 Dec 2026): every 0.25 deg land cell of points/grid_cells_025.csv inside BOX, leads 21-72 h,
    # member mean and sd of wind100_ms, ghi_wm2, temp_c -> history_ens_grid/<yyyy-mm>/<CC>.parquet
    "grid": dict(points=None, out="history_ens_grid", countries={}, sub={}, sea={}, grid=True,
                 leads=pd.to_timedelta(np.arange(21, 73, 3), unit="h")),
    "cap": dict(points=None, out="history_ens_cap", countries={}, sub={}, sea={},
                cap={"DE_WINDCAP": ("DE", "wind"), "DE_PVCAP": ("DE", "pv"), "FR_WINDCAP": ("FR", "wind"),
                     "FR_PVCAP": ("FR", "pv"), "CH_PVCAP": ("CH", "pv")}),
}
CAP = None                                         # {region: (country, tech)} for --set cap
MEMBERS = False                                    # --set members / members_cap: write every member, leads 21-72 h
MEMBER_LEADS = pd.to_timedelta(np.arange(21, 73, 3), unit="h")
GUST = False                                       # --set gust: history_gust() instead of history()
EXTRA_POINTS = Path(__file__).resolve().parent.parent / "points" / "extra_points.csv"


def use_set(name):
    """Switch the module to a point / region set (keeps the core defaults when name == 'core')."""
    global POINTS, OUT, COUNTRIES, SUBREGIONS, SEA, KEEP, CAP, MEMBERS, LEADS, GUST, GRID
    c = SETS[name]
    if name == "core":
        return
    GUST = bool(c.get("gust"))
    GRID = bool(c.get("grid"))
    CAP = c.get("cap")
    POINTS = c["points"]
    OUT = DATA_HOME / "data" / "weather_fc" / c["out"]
    COUNTRIES, SUBREGIONS, SEA = c["countries"], c["sub"], c["sea"]
    KEEP = set(c["sub"]) | set(c["sea"]) | set(c.get("keep", ()))   # helper country masks are not written
    if c.get("members"):
        MEMBERS, LEADS = True, MEMBER_LEADS
    if c.get("leads") is not None:
        LEADS = c["leads"]


KEEP = None
GRID = False
GRID_CELLS = Path(__file__).resolve().parents[1] / "points" / "grid_cells_025.csv"


def grid_history(box, inits, t0):
    """--set grid: per month, member mean / sd per cell -> OUT/<yyyy-mm>/<CC>.parquet (resumable per month)."""
    blat, blon = box.latitude.values, box.longitude.values
    cells = pd.read_csv(GRID_CELLS)
    cells = cells[(cells.lat <= blat.max()) & (cells.lat >= blat.min()) & (cells.lon >= blon.min()) & (cells.lon <= blon.max())]
    ii = np.array([int(np.abs(blat - y).argmin()) for y in cells.lat])
    jj = np.array([int(np.abs(blon - x).argmin()) for x in cells.lon])
    areas = sorted(cells.area.unique())
    print(f"grid: {len(cells)} cells in {len(areas)} areas inside the box", flush=True)
    today = pd.Timestamp.utcnow().strftime("%Y-%m")
    lead_h = (LEADS / pd.Timedelta(hours=1)).astype(int)
    for m in sorted({i.strftime("%Y-%m") for i in inits}):
        files = {a: OUT / m / f"{a}.parquet" for a in areas}
        if m < today and all(f.exists() for f in files.values()):
            continue
        if time.time() - t0 > MAX_MIN * 60:
            print(f"time limit of {MAX_MIN} min reached; the rest next run", flush=True); break
        t1 = time.time()
        parts = []
        mi = inits[inits.strftime("%Y-%m") == m]
        for init in mi:
            try:
                sub = box.sel(init_time=init).load()
            except Exception as ex:
                print(f"{init}: {type(ex).__name__}", flush=True); continue
            u, v = sub["u"].values[:, :, ii, jj], sub["v"].values[:, :, ii, jj]     # (lead, member, cell)
            f = {"wind100_ms": np.sqrt(u * u + v * v), "ghi_wm2": sub["ghi"].values[:, :, ii, jj],
                 "temp_c": sub["temp"].values[:, :, ii, jj]}
            nl, nc = len(lead_h), len(cells)
            d = pd.DataFrame({"init_utc": pd.Timestamp(init).strftime("%Y-%m-%d %H:%M"),
                              "lead_h": np.repeat(lead_h, nc), "point": np.tile(cells.point.values, nl),
                              "area": np.tile(cells.area.values, nl)})
            for k, x in f.items():
                d[f"{k}_mean"] = np.round(x.mean(axis=1).reshape(-1), 2).astype("float32")
                d[f"{k}_sd"] = np.round(x.std(axis=1).reshape(-1), 2).astype("float32")
            parts.append(d)
        if not parts:
            continue
        d = pd.concat(parts, ignore_index=True)
        (OUT / m).mkdir(parents=True, exist_ok=True)
        for a, fpath in files.items():
            d[d.area == a].drop(columns="area").to_parquet(fpath, index=False, compression="zstd")
        print(f"{m}: {len(mi)} runs x {len(cells)} cells in {time.time() - t1:.0f}s (total {(time.time() - t0) / 60:.0f} min)",
              flush=True)


def open_ds(parallel=False):
    import dynamical_catalog as dc
    return dc.open(DATASET, chunks={} if parallel else None)


def inspect():
    ds = open_ds()
    print(ds)
    print("init_time", str(ds.init_time.values[0]), "..", str(ds.init_time.values[-1]), len(ds.init_time))


def power_curve(ms):
    return np.clip((ms ** 3 - 27.0) / (1728.0 - 27.0), 0, 1)


def region_weights(lat, lon):
    """{region: (lat x lon) weights summing to 1}: country masks (Natural Earth 1:50m via regionmask) x cos(lat)."""
    import regionmask
    ne = regionmask.defined_regions.natural_earth_v5_0_0.countries_50
    mask = ne.mask(lon, lat).values                       # region number or NaN (sea)
    num = {name: i for i, name in zip(ne.numbers, ne.names)}
    LA, LO = np.meshgrid(lat, lon, indexing="ij")
    cosw = np.cos(np.deg2rad(LA))
    out = {}
    for k, name in COUNTRIES.items():
        out[k] = np.where(mask == num[name], cosw, 0.0)
    for k, (base, (la0, la1), (lo0, lo1)) in SUBREGIONS.items():
        out[k] = np.where((out[base] > 0) & (LA >= la0) & (LA <= la1) & (LO >= lo0) & (LO <= lo1), cosw, 0.0)
    for k, ((la0, la1), (lo0, lo1)) in SEA.items():
        out[k] = np.where(np.isnan(mask) & (LA >= la0) & (LA <= la1) & (LO >= lo0) & (LO <= lo1), cosw, 0.0)
    for k in list(out):
        if KEEP is not None and k not in KEEP:
            out.pop(k); continue
        s = out[k].sum()
        if s == 0:
            print("no cells for", k); out.pop(k); continue
        out[k] = out[k] / s
        print(f"region {k}: {int((out[k] > 0).sum())} cells", flush=True)
    return out


def cap_weights(lat, lon):
    """--set cap: {year: {region: (lat x lon) weights summing to 1}} from the capacity grid (MW per 0.25° cell in
    operation on 1 Jan of the year); cells outside the box are dropped."""
    g = pd.read_csv(DATA_HOME / "data" / "weather_fc" / "capacity_grid" / "capacity_grid.csv.gz")
    out = {}
    for y, gy in g.groupby("year"):
        W = {}
        for r, (c, t) in CAP.items():
            x = gy[(gy.country == c) & (gy.tech == t)]
            i = np.abs(lat[:, None] - x.lat.values[None, :]).argmin(axis=0)
            j = np.abs(lon[:, None] - x.lon.values[None, :]).argmin(axis=0)
            inside = (np.abs(lat[i] - x.lat.values) < 0.13) & (np.abs(lon[j] - x.lon.values) < 0.13)
            w = np.zeros((len(lat), len(lon)))
            np.add.at(w, (i[inside], j[inside]), x.mw.values[inside])
            if w.sum() > 0:
                W[r] = w / w.sum()
        out[int(y)] = W
    last = max(out)
    print("capacity weights:", {r: int((w > 0).sum()) for r, w in out[last].items()}, "cells (", last, ")", flush=True)
    return out


def one_init(sub, W, pts_idx, init):
    """sub: loaded Dataset (lead, member, lat, lon) for one init -> (point rows, region rows) as DataFrames."""
    u, v = sub["u"].values, sub["v"].values                   # (lead, member, lat, lon)
    ws = np.sqrt(u * u + v * v)
    fields = {"wind100_ms": ws, "ghi_wm2": sub["ghi"].values, "temp_c": sub["temp"].values,
              "precip_mmh": sub["pr"].values * 3600.0}
    nl = len(LEADS)
    base = {"init_utc": np.repeat(pd.Timestamp(init).strftime("%Y-%m-%d %H:%M"), nl),
            "lead_h": (LEADS / pd.Timedelta(hours=1)).astype(int),
            "valid_utc": (pd.Timestamp(init) + LEADS).strftime("%Y-%m-%d %H:%M")}
    prow = {}
    for p, (i, j) in pts_idx.items():
        d = dict(base)
        for k, f in fields.items():
            x = f[:, :, i, j]                                  # (lead, member)
            d[f"{k}_ctl"] = x[:, 0]
            d[f"{k}_mean"] = x.mean(axis=1)
            if k != "precip_mmh":
                d[f"{k}_sd"] = x.std(axis=1)
        prow[p] = pd.DataFrame(d)
    rfields = {"wind_cf": power_curve(ws), "ghi_wm2": fields["ghi_wm2"], "temp_c": fields["temp_c"],
               "precip_mmh": fields["precip_mmh"]}
    rrow = {}
    if MEMBERS:                                                # every member, long format (lead x member rows)
        nm = ws.shape[1]
        for r, w in W.items():
            d = {k: np.repeat(v, nm) for k, v in base.items()}
            d["member"] = np.tile(np.arange(nm), nl)
            for k in ("wind_cf", "ghi_wm2", "temp_c"):
                d[k] = np.einsum("lmij,ij->lm", np.nan_to_num(rfields[k]), w).reshape(-1)
            rrow[r] = pd.DataFrame(d)
        return prow, rrow
    for r, w in W.items():
        d = dict(base)
        for k, f in rfields.items():
            x = np.einsum("lmij,ij->lm", np.nan_to_num(f), w)  # region value per lead and member
            d[f"{k}_ctl"] = x[:, 0]
            d[f"{k}_mean"] = x.mean(axis=1)
            d[f"{k}_sd"] = x.std(axis=1)
            d[f"{k}_p10"] = np.percentile(x, 10, axis=1)
            d[f"{k}_p90"] = np.percentile(x, 90, axis=1)
        rrow[r] = pd.DataFrame(d)
    return prow, rrow


def append(path, new):
    path.parent.mkdir(parents=True, exist_ok=True)
    key = ["init_utc", "lead_h", "member"] if "member" in new else ["init_utc", "lead_h"]
    if path.exists():
        old = pd.read_csv(path)
        new = pd.concat([old, new]).drop_duplicates(key, keep="last")
    new = new.sort_values(key)
    num = new.select_dtypes("number").columns.drop(["lead_h", "member"], errors="ignore")
    new[num] = new[num].round(4)
    if "member" in new:                                        # members: 3 decimals (wind_cf 4) to keep the files small
        for c in ("ghi_wm2", "temp_c"):
            new[c] = new[c].round(1 if c == "ghi_wm2" else 2)
    new.to_csv(path, index=False, compression={"method": "gzip", "mtime": 0})


def history(start, end):
    import dask
    dask.config.set(scheduler="threads", num_workers=16)
    t0 = time.time()
    ds = open_ds(parallel=True)
    lat = ds.latitude.values
    lats = slice(*BOX["lat"]) if lat[0] > lat[-1] else slice(*BOX["lat"][::-1])
    box = ds[list(VARS)].rename(VARS).sel(latitude=lats, longitude=slice(*BOX["lon"]), lead_time=LEADS)
    inits = pd.DatetimeIndex(ds.init_time.values)
    inits = inits[(inits >= pd.Timestamp(start)) & (inits <= pd.Timestamp(end))]
    if GRID:
        return grid_history(box, inits, t0)
    blat, blon = box.latitude.values, box.longitude.values
    WY = cap_weights(blat, blon) if CAP else None
    W = WY[max(WY)] if CAP else region_weights(blat, blon)
    pts = pd.read_csv(POINTS) if POINTS is not None else pd.DataFrame(columns=["point", "lat", "lon"])
    pts_idx = {p.point: (int(np.abs(blat - p.lat).argmin()), int(np.abs(blon - p.lon).argmin()))
               for p in pts.itertuples()}
    inits = pd.DatetimeIndex(ds.init_time.values)
    inits = inits[(inits >= pd.Timestamp(start)) & (inits <= pd.Timestamp(end))]
    dirs = [OUT / "points" / p for p in pts_idx] + [OUT / "regions" / r for r in W]
    done = None
    for d in dirs:
        m = {f.name[:7] for f in d.glob("*.csv.gz")} if d.exists() else set()
        done = m if done is None else done & m
    last = max(done) if done else None
    for m in sorted({i.strftime("%Y-%m") for i in inits}):
        # finished months are skipped, except the latest one (it may still have been incomplete)
        if m in done and m != last:
            continue
        if time.time() - t0 > MAX_MIN * 60:
            print(f"time limit of {MAX_MIN} min reached; the rest next run", flush=True); break
        t1 = time.time()
        P, R = {}, {}
        mi = inits[inits.strftime("%Y-%m") == m]
        for init in mi:
            try:
                sub = box.sel(init_time=init).load()
            except Exception as ex:                               # a broken run must not stop the backfill
                print(f"{init}: {repr(ex)[:200]}", flush=True); continue
            Wi = WY[min(max(init.year, min(WY)), max(WY))] if CAP else W   # weights of the init's year
            prow, rrow = one_init(sub, Wi, pts_idx, init)
            for k, v in prow.items():
                P.setdefault(k, []).append(v)
            for k, v in rrow.items():
                R.setdefault(k, []).append(v)
        for k, v in P.items():
            append(OUT / "points" / k / f"{m}.csv.gz", pd.concat(v))
        for k, v in R.items():
            append(OUT / "regions" / k / f"{m}.csv.gz", pd.concat(v))
        print(f"{m}: {len(mi)} runs in {time.time() - t1:.0f}s (total {(time.time() - t0) / 60:.0f} min)", flush=True)


def history_gust(start, end):
    """--set gust: member statistics of the 10 m gust at the core + extra points. Reads one small lat/lon box per
    zarr chunk holding points (a vectorised .sel over all points would load the whole box between them: OOM)."""
    import sys
    import dask
    dask.config.set(scheduler="threads", num_workers=16)
    t0 = time.time()
    hung = 0
    # dask over the INNER zarr chunks: chunks={} gives one task per shard (GBs: the runner ran out of memory), plain
    # backend reads from threads hung after ~30 min
    import dynamical_catalog as dc
    ds = dc.open(DATASET, chunks={"init_time": 1, "lead_time": -1, "ensemble_member": -1, "latitude": 32, "longitude": 32})
    if "wind_gust_10m" not in ds.data_vars:
        print("wind_gust_10m not in the dataset", flush=True); return 1
    pts = pd.read_csv(POINTS)
    if EXTRA_POINTS.exists():
        x = pd.read_csv(EXTRA_POINTS)
        pts = pd.concat([pts, x[~x.point.isin(pts.point)]], ignore_index=True)
    lon = pts.lon.values % 360 if float(ds.longitude.max()) > 180 else pts.lon.values
    var = ds["wind_gust_10m"]
    mem = [d for d in var.dims if d not in ("init_time", "lead_time", "latitude", "longitude")][0]
    nmem = var.sizes[mem]
    la, lo = ds.latitude.values, ds.longitude.values
    ilat = np.array([int(np.abs(la - v).argmin()) for v in pts.lat.values])
    ilon = np.array([int(np.abs(lo - v).argmin()) for v in lon])
    ch = var.encoding.get("chunks") or var.encoding.get("preferred_chunks")
    ck = dict(zip(var.dims, ch)) if isinstance(ch, (tuple, list)) else dict(ch or {})
    cl, cn = int(ck.get("latitude", 32)), int(ck.get("longitude", 32))
    keys = list(zip(ilat // cl, ilon // cn))
    groups = [np.array([k for k, c in enumerate(keys) if c == u]) for u in sorted(set(keys))]
    inits = pd.DatetimeIndex(ds.init_time.values)
    inits = inits[(inits >= pd.Timestamp(start)) & (inits <= pd.Timestamp(end))]
    done = None
    for p in pts.point:
        d = OUT / "points" / p
        m = {f.name[:7] for f in d.glob("*.csv.gz")} if d.exists() else set()
        done = m if done is None else done & m
    done = done or set()
    last = max(done) if done else None
    print(f"gust: {len(pts)} points in {len(groups)} chunk groups ({cl}x{cn} cells), {len(inits)} runs in range, "
          f"{len(done)} months stored", flush=True)

    nl = len(LEADS)
    lead_h = (LEADS / pd.Timedelta(hours=1)).astype(int)
    for m in sorted({i.strftime("%Y-%m") for i in inits}):
        if m in done and m != last:
            continue
        if time.time() - t0 > MAX_MIN * 60:
            print(f"time limit of {MAX_MIN} min reached; the rest next run", flush=True); break
        t1 = time.time()
        mi = inits[inits.strftime("%Y-%m") == m]
        a = np.full((len(mi), nl, len(pts), nmem), np.nan, dtype="float32")
        lazy, keys = [], []
        for i, init in enumerate(mi):
            for grp in groups:
                ii, jj = ilat[grp], ilon[grp]
                lazy.append(var.sel(init_time=init, lead_time=LEADS).isel(
                    latitude=slice(int(ii.min()), int(ii.max()) + 1), longitude=slice(int(jj.min()), int(jj.max()) + 1))
                    .transpose("lead_time", "latitude", "longitude", mem).data)
                keys.append((i, grp, ii - ii.min(), jj - jj.min()))
        got = _compute_timeout(lazy, 900)
        if got is None:              # hung or failed (2025-07 hung three times on Actions): one run at a time
            print(f"{m}: month read hung or failed; reading run by run", flush=True)
            got = []
            for i in range(len(mi)):
                part = [lz for lz, kk in zip(lazy, keys) if kk[0] == i]
                g1 = _compute_timeout(part, 180)
                if g1 is None:
                    print(f"{m}: run {mi[i]:%Y-%m-%d} skipped (hung or failed)", flush=True); hung += 1
                    g1 = [None] * len(part)
                got.extend(g1)
        for (i, grp, di, dj), box in zip(keys, got):
            if box is not None:
                a[i][:, grp, :] = np.asarray(box)[:, di, dj, :]
        for j, p in enumerate(pts.point):
            parts = []
            for i, init in enumerate(mi):
                x = a[i, :, j, :]
                if np.isnan(x).all():
                    continue
                with np.errstate(all="ignore"):
                    parts.append(pd.DataFrame({
                        "init_utc": np.repeat(init.strftime("%Y-%m-%d %H:%M"), nl), "lead_h": lead_h,
                        "valid_utc": (init + LEADS).strftime("%Y-%m-%d %H:%M"),
                        "gust10_ms_ctl": x[:, 0], "gust10_ms_mean": np.nanmean(x, axis=1),
                        "gust10_ms_sd": np.nanstd(x, axis=1), "gust10_ms_p90": np.nanpercentile(x, 90, axis=1)}))
            if parts:
                append(OUT / "points" / p / f"{m}.csv.gz", pd.concat(parts))
        print(f"{m}: {len(mi)} runs x {len(pts)} points in {time.time() - t1:.0f}s "
              f"(total {(time.time() - t0) / 60:.0f} min)", flush=True)
    if hung:                         # a hung read thread would block the interpreter exit; files are written
        print(f"gust: {hung} runs skipped (hung reads)", flush=True)
        sys.stdout.flush()
        os._exit(0)
    return 0


def _compute_timeout(lazy, seconds):
    """dask.compute in a daemon thread; None if it fails or takes longer than `seconds` (zarr reads can hang)."""
    import threading
    import dask
    out = {}

    def run():
        try:
            out["v"] = dask.compute(*lazy)
        except Exception as ex:
            out["e"] = f"{type(ex).__name__}: {str(ex)[:120]}"
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(seconds)
    if "e" in out:
        print(f"  read failed ({out['e']})", flush=True)
    return list(out["v"]) if "v" in out else None


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["inspect", "history"])
    ap.add_argument("--start", default="2020-10-15")
    ap.add_argument("--end", default=pd.Timestamp.utcnow().strftime("%Y-%m-%d"))
    ap.add_argument("--set", default="core", choices=sorted(SETS), help="point / region set (default core)")
    a = ap.parse_args()
    use_set(a.set)
    if a.mode == "inspect":
        inspect()
    elif GUST:
        raise SystemExit(history_gust(a.start, a.end))
    else:
        history(a.start, a.end)
