#!/usr/bin/env python3
"""Fresh weather runs and TSO forecasts for the 07:00 and 10:25 (Europe/Zurich) issues of the Swiss spot forecast,
stored point-in-time (fetch time and run time on every row), so later backtests use only what was really out.
Added 2 Dec 2026 (fresh-weather thread; spot-ensemble CH/results/fresh_weather_20261202).

  availability  which runs of each source are published right now, and when (Last-Modified of the run's last
                needed step): DWD ICON global / ICON-EU / ICON-D2, ECMWF open data IFS HRES + ENS (0.25°),
                NOAA GFS 0.25° -> data/weather_fc/availability/<yyyy-mm>.csv (one row per check x source x run).
                Answers "is run X out by 07:00 / 10:25?" with real publication times instead of schedules.
  tso           ENTSO-E day-ahead wind / solar generation forecasts (A69, A01; psr B16 solar, B18 offshore,
                B19 onshore) for delivery day D = tomorrow (local), for DE_LU, FR, AT, IT_NORTH, CH, as they stand at
                the fetch time -> data/entsoe/wsfc_snapshots/<yyyy-mm>.csv.gz (fetch_utc, zone, psr, ts_utc, mw).
                Hours missing at a fetch = not yet published at that time (that is the point of the snapshot).
  icon_eu       DWD ICON-EU forecast history from dynamical.org (Icechunk Zarr, CC BY 4.0, "DWD ICON-EU data
                processed by dynamical.org"), every init (00/06/12/18 UTC), leads 0-72 h, the 37 weather points
                -> data/weather_fc/history_icon_eu/<point>/<yyyy-mm>.csv.gz. Product-safe ICON history (the
                existing history_icon is Open-Meteo free tier, non-commercial). Resumable by init time.
  inspect_icon  print the dynamical.org ICON-EU dataset (variables, init range, leads) — run once first.
  icon_eu_dwd   the same ICON-EU runs straight from DWD open data (opendata.dwd.de v1 layout, CC BY 4.0, "Source:
                Deutscher Wetterdienst"), for the inits DWD still serves (the last ~24 h of runs):
                00/06/12/18 UTC, leads 0-72 h, same 37 points, same columns and files as icon_eu (added 6 Dec 2026,
                user: dynamical.org stopped after 3 Dec). The v1 layout serves the native icosahedral grid (~6.5 km);
                each point takes the nearest cell centre (CLAT / CLON of the run). T_2M K ->
                deg C; U/V_10M -> speed (no 100 m wind in ICON-EU single-level, as in icon_eu); CLCT %; ASWDIR_S and
                ASWDIFD_S are averages since the run start, turned into the mean of the hour ending at the lead
                (n*A(n) - (n-1)*A(n-1)), GHI = direct + diffuse; lead 0 has no GHI (as icon_eu). A run is written only
                when every step of every variable was read, so a run DWD is still uploading or replacing is skipped.

Logs print counts, run times and status only (public repo). Licences: DWD open data CC BY 4.0 (source: Deutscher
Wetterdienst); ECMWF open data CC BY 4.0 + ECMWF terms; NOAA GFS public domain; ENTSO-E A69 on the free re-use
list (cite ENTSO-E Transparency Platform). Only directory listings / HTTP HEAD are used for the availability check.

    python collect_fresh_runs.py availability [--tag 0700|1025]
    python collect_fresh_runs.py tso [--tag ...]
    python collect_fresh_runs.py icon_eu [--start 2026-02-10]   (the archive starts 10 Feb 2026)
    python collect_fresh_runs.py inspect_icon
    python collect_fresh_runs.py icon_eu_dwd
    python collect_fresh_runs.py icon_d2_dwd     (ICON-D2 2.2 km, 03/06 UTC runs, leads 0-48 -> history_icon_d2)
"""
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
POINTS = DATA_HOME / "data" / "weather_fc" / "points.csv"
UA = {"User-Agent": "collector-public/fresh-runs (research)"}
NOW = datetime.now(timezone.utc).replace(microsecond=0)
TZ = "Europe/Zurich"


def _arg(name, default=None):
    a = sys.argv
    return a[a.index(name) + 1] if name in a else default


def _tag():
    t = _arg("--tag")
    if t:
        return t
    loc = pd.Timestamp(NOW).tz_convert(TZ)
    return "0700" if loc.hour < 9 else "1025"          # the cron sets the time; the tag only labels it


def _append(f: Path, d: pd.DataFrame, keys):
    f.parent.mkdir(parents=True, exist_ok=True)
    gz = f.suffix == ".gz"
    old = pd.read_csv(f) if f.exists() else None
    new = d if old is None else pd.concat([old, d]).drop_duplicates(keys, keep="last")
    new.to_csv(f, index=False, compression={"method": "gzip", "mtime": 0} if gz else None)


# ------------------------------------------------------------------ availability (publication times)
def _head(url):
    """(exists, Last-Modified UTC string) of one file; never prints the URL body."""
    try:
        r = requests.head(url, headers=UA, timeout=30, allow_redirects=True)
        if r.status_code == 200:
            lm = r.headers.get("Last-Modified")
            return True, (pd.Timestamp(lm).tz_convert("UTC").strftime("%Y-%m-%d %H:%M:%S") if lm else "")
        return False, ""
    except requests.RequestException:
        return None, ""


def _runs_to_check():
    """Init times of the last 36 h (every 3 h)."""
    t = pd.Timestamp(NOW).floor("3h")
    return [t - pd.Timedelta(hours=3 * k) for k in range(13)]


def _dwd(model, init):
    """URL of the step that covers the end of tomorrow (local) for a DWD run, or None if the run does not reach it.
    DWD v1 layout since ~3 Dec 2026 (6 Dec: the old /grib/ paths answered 404 from 4 Dec, so availability showed 0)."""
    end = (pd.Timestamp(NOW).tz_convert(TZ).normalize() + pd.Timedelta(days=2)).tz_convert("UTC")
    step = int(np.ceil((end - init) / pd.Timedelta(hours=1)))
    if model == "icon_eu":
        if (init.hour % 6 and step > 30) or step > 120:
            return None, step
        step = step if step <= 78 else int(np.ceil(step / 3) * 3)
        return _dwd_v1("icon-eu", "T_2M", init, step), step
    if model == "icon":
        if init.hour % 6 or step > (180 if init.hour in (0, 12) else 120):
            return None, step
        step = step if step <= 78 else int(np.ceil(step / 3) * 3)
        return _dwd_v1("icon", "T_2M", init, step), step
    if model == "icon_d2":
        if step > 48:
            return None, step
        return _dwd_v1("icon-d2", "T_2M", init, step), step
    raise ValueError(model)


def _ecmwf(stream, init):
    end = (pd.Timestamp(NOW).tz_convert(TZ).normalize() + pd.Timedelta(days=2)).tz_convert("UTC")
    step = int(np.ceil((end - init) / pd.Timedelta(hours=3)) * 3)
    if step > (144 if init.hour in (6, 18) else 360) or init.hour % 6:
        return None, step
    typ = "fc" if stream == "oper" else "ef"
    d, hh = init.strftime("%Y%m%d"), init.strftime("%H")
    stream_dir = stream if init.hour in (0, 12) else {"oper": "scda", "enfo": "enfo"}[stream]
    return (f"https://data.ecmwf.int/forecasts/{d}/{hh}z/ifs/0p25/{stream_dir}/"
            f"{d}{hh}0000-{step}h-{stream_dir}-{typ}.index"), step


def _gfs(init):
    end = (pd.Timestamp(NOW).tz_convert(TZ).normalize() + pd.Timedelta(days=2)).tz_convert("UTC")
    step = int(np.ceil((end - init) / pd.Timedelta(hours=1)))
    if init.hour % 6:
        return None, step
    d, hh = init.strftime("%Y%m%d"), init.strftime("%H")
    return (f"https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.{d}/{hh}/atmos/gfs.t{hh}z.pgrb2.0p25.f{step:03d}"), step


DYN = {"dynamical_ens": "ecmwf-ifs-ens-forecast-15-day-0-25-degree", "dynamical_icon_eu": "dwd-icon-eu-forecast-5-day"}


def _dynamical(tag):
    """Newest init time in the dynamical.org archives (what weather_ecmwf_ens.yml / icon_eu can fetch now): one row per
    dataset with the newest init and available=1; metadata only. Skipped when dynamical-catalog is not installed."""
    try:
        import dynamical_catalog as dc
    except ImportError:
        return []
    out = []
    for src, ds_id in DYN.items():
        try:
            last = pd.Timestamp(dc.open(ds_id).init_time.values[-1])
            out.append(dict(check_utc=NOW.strftime("%Y-%m-%d %H:%M:%S"), tag=tag, source=src,
                            init_utc=last.strftime("%Y-%m-%d %H:%M"), step_h=-1, available=1, last_modified_utc=""))
        except Exception as e:
            print(f"  {src}: metadata read failed ({type(e).__name__})")
    return out


def availability():
    tag, rows = _tag(), []
    for init in _runs_to_check():
        init = init.tz_localize("UTC") if init.tzinfo is None else init
        cands = [("icon_eu", *_dwd("icon_eu", init)), ("icon", *_dwd("icon", init)),
                 ("icon_d2", *_dwd("icon_d2", init)), ("ecmwf_hres", *_ecmwf("oper", init)),
                 ("ecmwf_ens", *_ecmwf("enfo", init)), ("gfs", *_gfs(init))]
        for src, url, step in cands:
            if url is None:
                continue
            ok, lm = _head(url)
            rows.append(dict(check_utc=NOW.strftime("%Y-%m-%d %H:%M:%S"), tag=tag, source=src,
                             init_utc=init.strftime("%Y-%m-%d %H:%M"), step_h=step,
                             available={True: 1, False: 0, None: -1}[ok], last_modified_utc=lm))
    rows += _dynamical(tag)
    d = pd.DataFrame(rows)
    _append(DATA_HOME / "data" / "weather_fc" / "availability" / f"{NOW:%Y-%m}.csv", d,
            ["check_utc", "source", "init_utc"])
    s = d[d.available == 1].groupby("source").init_utc.max()
    print(f"availability check {NOW:%Y-%m-%d %H:%M} UTC ({tag}): newest run covering tomorrow per source:")
    for k, v in s.items():
        print(f"  {k}: {v} UTC")
    print(f"  {int((d.available == -1).sum())} checks failed (network)")


# ------------------------------------------------------------------ TSO wind / solar forecasts (ENTSO-E A69)
def tso():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import entsoe_api as A
    token = os.environ.get("ENTSOE_TOKEN")
    if not token:
        print("::error::ENTSOE_TOKEN not set"); sys.exit(1)
    tag = _tag()
    day = pd.Timestamp(NOW).tz_convert(TZ).normalize() + pd.Timedelta(days=1)
    s, e = day.tz_convert("UTC"), (day + pd.Timedelta(days=1)).tz_convert("UTC")
    zones = {"DE_LU": "10Y1001A1001A82H", "FR": "10YFR-RTE------C", "AT": "10YAT-APG------L",
             "IT_NORTH": "10Y1001A1001A73I", "CH": "10YCH-SWISSGRIDZ"}
    rows = []
    for z, eic in zones.items():
        for psr in ("B16", "B18", "B19"):
            try:
                x = A.fetch(token, dict(documentType="A69", processType="A01", in_Domain=eic, psrType=psr,
                                        periodStart=s.strftime("%Y%m%d%H%M"), periodEnd=e.strftime("%Y%m%d%H%M")), tries=3)
            except RuntimeError as err:
                print(f"  {z} {psr}: failed ({str(err)[:80]})"); continue
            ser = A.parse_series(x)
            n = int(ser.notna().sum())
            print(f"  {z} {psr}: {n} hours for {day:%Y-%m-%d}")
            for t, v in ser.items():
                rows.append(dict(fetch_utc=NOW.strftime("%Y-%m-%d %H:%M:%S"), tag=tag, zone=z, psr=psr,
                                 target_day=day.strftime("%Y-%m-%d"), ts_utc=t.strftime("%Y-%m-%d %H:%M"),
                                 mw=round(float(v), 1)))
            time.sleep(1)
    if rows:
        _append(DATA_HOME / "data" / "entsoe" / "wsfc_snapshots" / f"{NOW:%Y-%m}.csv.gz", pd.DataFrame(rows),
                ["fetch_utc", "zone", "psr", "ts_utc"])
    print(f"tso snapshot {NOW:%Y-%m-%d %H:%M} UTC ({tag}): {len(rows)} values")


# ------------------------------------------------------------------ ICON-EU history (dynamical.org)
ICON_DS = os.environ.get("ICON_EU_DATASET", "dwd-icon-eu-forecast-5-day")
ICON_WANT = {"temperature_2m": "temp_c", "wind_u_100m": "u100", "wind_v_100m": "v100",
             "wind_u_10m": "u10", "wind_v_10m": "v10",
             "downward_short_wave_radiation_flux_surface": "ghi_wm2", "total_cloud_cover_atmosphere": "cloud_pct",
             # dynamical.org ICON-EU 0.2.0 (inspected 2 Dec 2026): no total shortwave and no 100 m wind; GHI = direct +
             # diffuse (both on the horizontal surface), wind only at 10 m. Archive from 10 Feb 2026, 00/06/12/18 UTC.
             "downward_direct_short_wave_radiation_flux_surface": "ghi_dir", "downward_diffuse_short_wave_radiation_flux_surface": "ghi_dif"}
ICON_OUT = DATA_HOME / "data" / "weather_fc" / "history_icon_eu"
MAX_MIN = float(os.environ.get("ICON_MAX_MIN", 300))


def _open_icon(parallel=False):
    import dynamical_catalog as dc
    return dc.open(ICON_DS, chunks={} if parallel else None)


def inspect_icon():
    try:
        ds = _open_icon()
    except Exception as e:                       # wrong id: list what the catalog has
        print("could not open", ICON_DS, "-", type(e).__name__, str(e)[:200])
        import dynamical_catalog as dc
        print([x for x in dir(dc) if not x.startswith("_")])
        for fn in ("list", "list_datasets", "catalog"):
            if hasattr(dc, fn):
                try:
                    print(fn, getattr(dc, fn)())
                except Exception as e2:
                    print(fn, "failed", str(e2)[:200])
        return
    print(ds)
    for v in ds.data_vars:
        print(f"{v}: dims={ds[v].dims} chunks={ds[v].encoding.get('chunks')} units={ds[v].attrs.get('units')}")
    print("init_time", str(ds.init_time.values[0]), "..", str(ds.init_time.values[-1]), len(ds.init_time))
    print("lead_time", ds.lead_time.values[:3], "..", ds.lead_time.values[-1])


def icon_eu(start):
    import dask
    import xarray as xr
    t0 = time.time()
    dask.config.set(scheduler="threads", num_workers=16)
    ds = _open_icon(parallel=True)
    have = {k: v for k, v in ICON_WANT.items() if k in ds.data_vars}
    print("variables:", sorted(have.values()), flush=True)
    pts = pd.read_csv(POINTS)
    lat = xr.DataArray(pts.lat.values, dims="point")
    lon = xr.DataArray(pts.lon.values % 360 if float(ds.longitude.max()) > 180 else pts.lon.values, dims="point")
    leads = pd.to_timedelta(np.arange(0, 73), unit="h")
    leads = leads[leads.isin(pd.to_timedelta(ds.lead_time.values))]
    inits = pd.DatetimeIndex(ds.init_time.values)
    inits = inits[inits >= pd.Timestamp(start)]
    done = None
    for p in pts.point:
        fs = sorted((ICON_OUT / p).glob("*.csv.gz"))
        s = set(pd.concat([pd.read_csv(f, usecols=["init_utc"]) for f in fs]).init_utc) if fs else set()
        done = s if done is None else done & s
    todo = inits[~inits.strftime("%Y-%m-%d %H:%M").isin(done or set())]
    print(f"{len(inits)} runs from {start}, {len(todo)} to fetch", flush=True)
    for m in sorted({i.strftime("%Y-%m") for i in todo}):
        if time.time() - t0 > MAX_MIN * 60:
            print(f"time limit of {MAX_MIN} min reached; the rest next run", flush=True); break
        mi = todo[todo.strftime("%Y-%m") == m]
        t1 = time.time()
        sub = ds[list(have)].sel(init_time=mi, lead_time=leads).sel(latitude=lat, longitude=lon, method="nearest").load()
        for k, p in enumerate(pts.point):
            d = sub.isel(point=k).to_dataframe().reset_index().rename(columns=have)
            if "u100" in d:
                d["wind100_ms"] = np.hypot(d.u100, d.v100)
            if "ghi_wm2" not in d and "ghi_dir" in d and "ghi_dif" in d:
                d["ghi_wm2"] = d.ghi_dir + d.ghi_dif
            if "u10" in d:
                d["wind10_ms"] = np.hypot(d.u10, d.v10)
            d["lead_h"] = (d.lead_time / pd.Timedelta(hours=1)).astype(int)
            d["init_utc"] = pd.to_datetime(d.init_time).dt.strftime("%Y-%m-%d %H:%M")
            d["valid_utc"] = (pd.to_datetime(d.init_time) + d.lead_time).dt.strftime("%Y-%m-%d %H:%M")
            cols = ["init_utc", "lead_h", "valid_utc"] + [c for c in ["temp_c", "wind100_ms", "wind10_ms", "ghi_wm2",
                                                                      "cloud_pct"] if c in d]
            _append(ICON_OUT / p / f"{m}.csv.gz", d[cols].round(2), ["init_utc", "lead_h"])
        print(f"{m}: {len(mi)} runs x {len(pts)} points ({time.time() - t1:.0f} s)", flush=True)
    print(f"done ({time.time() - t0:.0f} s)")


# ------------------------------------------------------------------ ICON-EU from DWD open data (6 Dec 2026)
DWD_V1 = "https://opendata.dwd.de/weather/nwp/v1/m"       # layout since ~3 Dec 2026 (old /icon-eu/grib/ is gone)
DWD_EU = f"{DWD_V1}/icon-eu/p"


def _dwd_v1(model, var, init, step):
    """URL of one step of one variable of a DWD run in the v1 open-data layout (uncompressed GRIB2)."""
    return f"{DWD_V1}/{model}/p/{var}/r/{init:%Y-%m-%dT%H}%3A00/s/PT{step:03d}H00M.grib2"
DWD_VARS = ["T_2M", "U_10M", "V_10M", "CLCT", "ASWDIR_S", "ASWDIFD_S"]
DWD_OPT = ["VMAX_10M"]     # 19 Dec 2026: 10 m gust (max since the previous output step) -> gust10_ms; optional, a
                           # missing gust file leaves the cell empty and never skips the run
DWD_LEADS = range(0, 73)


def _grib_values(raw):
    """All values of one GRIB2 message (raw or bz2 bytes) and its keys (missing keys -> None)."""
    import bz2
    import eccodes
    h = eccodes.codes_new_from_message(bz2.decompress(raw) if raw[:3] == b"BZh" else raw)
    try:
        g = {}
        for k in ("dataDate", "dataTime", "units", "gridType", "shortName", "missingValue"):
            try:
                g[k] = eccodes.codes_get(h, k)
            except eccodes.KeyValueNotFoundError:
                g[k] = None
        v = eccodes.codes_get_values(h)
        if g["missingValue"] is not None:
            v = np.where(v == g["missingValue"], np.nan, v)
        return v, g
    finally:
        eccodes.codes_release(h)


def _nearest_cells(clat, clon, pts):
    """Index of the nearest cell centre of an unstructured (icosahedral) grid for each point (great-circle)."""
    if np.nanmax(np.abs(clat)) <= np.pi / 2 + 1e-6:          # radians in the file
        clat, clon = np.degrees(clat), np.degrees(clon)
    la, lo = np.radians(clat), np.radians(clon)
    xyz = np.c_[np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)]
    idx, dist = [], []
    for plat, plon in zip(pts.lat.values, pts.lon.values):
        a, b = np.radians(plat), np.radians(plon)
        dot = xyz @ np.array([np.cos(a) * np.cos(b), np.cos(a) * np.sin(b), np.sin(a)])
        k = int(np.argmax(dot)); idx.append(k); dist.append(6371 * np.arccos(min(1.0, dot[k])))
    _nearest_cells.dist = np.array(dist)                  # per point (km); ICON-D2 drops points outside its domain
    return np.array(idx), max(dist)


def _grib_points(raw, pts):
    """Values at the nearest grid points of a regular lat-lon GRIB2 message (raw or bz2 bytes), plus the run keys."""
    import bz2
    import eccodes
    h = eccodes.codes_new_from_message(bz2.decompress(raw) if raw[:3] == b"BZh" else raw)
    try:
        g = {}
        for k in ("Ni", "Nj", "latitudeOfFirstGridPointInDegrees", "longitudeOfFirstGridPointInDegrees",
                  "iDirectionIncrementInDegrees", "jDirectionIncrementInDegrees", "jScansPositively", "dataDate",
                  "dataTime", "units", "gridType", "shortName", "missingValue"):
            try:
                g[k] = eccodes.codes_get(h, k)
            except eccodes.KeyValueNotFoundError:
                g[k] = None
        need = [k for k in ("Ni", "Nj", "latitudeOfFirstGridPointInDegrees", "longitudeOfFirstGridPointInDegrees",
                            "iDirectionIncrementInDegrees", "jDirectionIncrementInDegrees", "dataDate", "dataTime")
                if g[k] is None]
        if need:
            raise ValueError(f"grid {g['gridType']}, {eccodes.codes_get_size(h, 'values')} values, keys missing: "
                             f"{need[:2]}")
        if g["gridType"] not in ("regular_ll", None):
            raise ValueError(f"grid {g['gridType']}")
        v = eccodes.codes_get_values(h)
        lat0, lon0 = g["latitudeOfFirstGridPointInDegrees"], g["longitudeOfFirstGridPointInDegrees"]
        dj = g["jDirectionIncrementInDegrees"] * (-1 if g["jScansPositively"] == 0 else 1)
        j = np.rint((pts.lat.values - lat0) / dj).astype(int)
        i = np.rint(((pts.lon.values - lon0) % 360) / g["iDirectionIncrementInDegrees"]).astype(int)
        if (j < 0).any() or (j >= g["Nj"]).any() or (i < 0).any() or (i >= g["Ni"]).any():
            raise ValueError("point outside the grid")
        out = v[j * g["Ni"] + i]
        if g["missingValue"] is not None:
            out = np.where(out == g["missingValue"], np.nan, out)
        return out, g
    finally:
        eccodes.codes_release(h)


def icon_eu_dwd(model="icon-eu", out=None, hours=None, leads=None, keep=5, every=6):
    """ICON-EU (default) or another DWD v1 model at the 37 points. Option added 7 Dec 2026 (thread "Add
    high-resolution morning weather runs"): model="icon-d2" -> data/weather_fc/history_icon_d2, runs 03/06 UTC,
    leads 0-48 (python collect_fresh_runs.py icon_d2_dwd). Defaults keep the ICON-EU output unchanged."""
    global ICON_OUT
    ICON_OUT_SAVED, ICON_OUT = ICON_OUT, (out or ICON_OUT)
    try:
        return _icon_dwd(model, hours, leads or DWD_LEADS, keep, every)
    finally:
        ICON_OUT = ICON_OUT_SAVED


def _icon_dwd(model, hours, leads, keep, every):
    from concurrent.futures import ThreadPoolExecutor
    t0 = time.time()
    pts = pd.read_csv(POINTS)
    done = None
    for p in pts.point:
        fs = sorted((ICON_OUT / p).glob("*.csv.gz"))[-2:]
        if not fs and model != "icon-eu":                  # outside the limited-area domain
            continue
        s = set(pd.concat([pd.read_csv(f, usecols=["init_utc"]) for f in fs]).init_utc) if fs else set()
        done = s if done is None else done & s
    done = done or set()
    H, hc0 = None, None
    if model == "icon-d2":          # HIRES_CELLS=1 (22 Dec 2026): also the ~10 % cell lattice, see collect_hires_weather
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import collect_hires_weather as H
        hc0 = H._cells("icon_d2")
    sess = requests.Session()

    def get(url):
        for k in range(3):
            try:
                r = sess.get(url, headers=UA, timeout=60)
                if r.status_code == 404:
                    return None
                r.raise_for_status()
                return r.content
            except requests.RequestException:
                time.sleep(5 * (k + 1))
        return None

    last = pd.Timestamp(NOW).floor(f"{every}h")
    inits = [last - pd.Timedelta(hours=every * k) for k in range(keep)]   # each run folder keeps its latest run
    if hours:
        inits = [i for i in inits if i.hour in hours]
    rc, wrote = 0, 0
    for init in sorted(inits):
        key = init.strftime("%Y-%m-%d %H:%M")
        fc = DATA_HOME / "data" / "weather_fc" / "history_icon_d2_cells" / f"{init:%Y-%m}" / f"{init:%Y%m%d%H}.parquet"
        if key in done and (hc0 is None or fc.exists()):
            print(f"{key}: stored", flush=True); continue
        jobs = [(v, n, _dwd_v1(model, v, init, n)) for v in DWD_VARS for n in leads]
        ojobs = [(v, n, _dwd_v1(model, v, init, n)) for v in DWD_OPT for n in leads]
        with ThreadPoolExecutor(16) as ex:
            raws = list(ex.map(lambda j: get(j[2]), jobs))
            oraws = list(ex.map(lambda j: get(j[2]), ojobs))
        cells = None                    # v1 layout: native icosahedral grid; cell centres from CLAT / CLON
        hc, hidx, hv = None, None, {}
        try:
            cl = [get(_dwd_v1(model, c, init, 0)) for c in ("CLAT", "CLON")]
            if all(cl):
                cells, km = _nearest_cells(_grib_values(cl[0])[0], _grib_values(cl[1])[0], pts)
                if hc0 is not None:
                    hc, hidx = H._cells_nearest(_grib_values(cl[0])[0], _grib_values(cl[1])[0], hc0, 3)
                if model != "icon-eu":                     # limited-area model: points outside are not written
                    inside = _nearest_cells.dist < 10
                    km = float(_nearest_cells.dist[inside].max())
                    print(f"{key}: {int(inside.sum())} of {len(pts)} points inside the {model} domain", flush=True)
                print(f"{key}: native grid, {len(cells)} points matched, farthest cell centre {km:.1f} km",
                      flush=True)
        except Exception as e:
            print(f"{key}: CLAT / CLON not read ({type(e).__name__})", flush=True)
        miss = sum(r is None for r in raws)
        if miss:
            print(f"{key}: {miss} of {len(jobs)} files not served (run incomplete or replaced), skipped", flush=True)
            continue
        vals, units = {}, {}
        try:
            for (v, n, _), raw in zip(jobs, raws):
                if cells is not None:
                    allv, g = _grib_values(raw)
                    if g["gridType"] != "unstructured_grid":
                        raise ValueError(f"{v} step {n}: grid {g['gridType']}, expected unstructured_grid")
                    x = allv[cells]
                    if hidx is not None:
                        hv[(v, n)] = allv[hidx]
                else:
                    x, g = _grib_points(raw, pts)
                if f"{g['dataDate']}{g['dataTime']:04d}" != init.strftime("%Y%m%d%H%M"):
                    raise ValueError(f"{v} step {n}: run time in the file differs from the file name")
                vals[(v, n)], units[v] = x, (g["units"], g["shortName"])
        except Exception as e:                                             # log the error class and reason only
            print(f"{key}: decode failed ({type(e).__name__}: {str(e)[:80]})", flush=True); rc = 1; continue
        ovals = {}
        for (v, n, _), raw in zip(ojobs, oraws):                           # optional fields: errors only log
            if raw is None:
                continue
            try:
                if cells is not None:
                    allv, g = _grib_values(raw)
                    x = allv[cells]
                else:
                    x, g = _grib_points(raw, pts)
                if g["units"] in ("m s**-1", "m s-1") and f"{g['dataDate']}{g['dataTime']:04d}" == init.strftime("%Y%m%d%H%M"):
                    ovals[(v, n)] = x
            except Exception:
                pass
        print(f"{key}: optional fields {DWD_OPT}: {len(ovals)} of {len(ojobs)} files read", flush=True)
        wm2 = ("W m**-2", "W m-2")                                         # both spellings seen (v1: "W m-2")
        want = {"T_2M": ("K",), "U_10M": ("m s**-1", "m s-1"), "V_10M": ("m s**-1", "m s-1"), "CLCT": ("%",),
                "ASWDIR_S": wm2, "ASWDIFD_S": wm2}
        print(f"{key}: GRIB units / short names {units}", flush=True)       # names only
        bad = {v: u for v, u in units.items() if u[0] not in want[v]}
        if bad:
            print(f"{key}: unexpected units {bad}; not written", flush=True); rc = 1; continue
        rows = []
        for n in leads:
            rad = {}
            for v in ("ASWDIR_S", "ASWDIFD_S"):
                rad[v] = None if n == 0 else n * vals[(v, n)] - (n - 1) * vals[(v, n - 1)]
            for k, p in enumerate(pts.point):
                ghi = None if n == 0 else max(0.0, float(rad["ASWDIR_S"][k] + rad["ASWDIFD_S"][k]))  # de-averaging
                # leaves night values of about -0.2 W/m2 (rounding of the averages); 0 there, as the GFS reader does
                gu = ovals.get(("VMAX_10M", n))
                rows.append((p, key, n, (init + pd.Timedelta(hours=n)).strftime("%Y-%m-%d %H:%M"),
                             vals[("T_2M", n)][k] - 273.15, float(np.hypot(vals[("U_10M", n)][k], vals[("V_10M", n)][k])),
                             ghi, vals[("CLCT", n)][k], None if gu is None else float(gu[k])))
        d = pd.DataFrame(rows, columns=["point", "init_utc", "lead_h", "valid_utc", "temp_c", "wind10_ms", "ghi_wm2",
                                        "cloud_pct", "gust10_ms"])
        print(f"{key}: {len(jobs)} files, {len(pts)} points, {int(d.temp_c.notna().sum())} rows with values; units "
              f"as expected", flush=True)                                  # counts only (public log)
        if cells is not None and model != "icon-eu":
            d = d[d.point.isin(pts.point[_nearest_cells.dist < 10])]
        for p, g in d.groupby("point"):
            _append(ICON_OUT / p / f"{init:%Y-%m}.csv.gz", g.drop(columns="point").round(2), ["init_utc", "lead_h"])
        cl = [n for n in H._d1_leads(init, leads) if n > 0] if hidx is not None else []
        if cl:
            def acc(n):
                return n * (hv[("ASWDIR_S", n)] + hv[("ASWDIFD_S", n)])
            H._write_cells("icon_d2", init, hc, {
                "lead_h": cl, "temp_c": np.array([hv[("T_2M", n)] - 273.15 for n in cl]),
                "wind10_ms": np.array([np.hypot(hv[("U_10M", n)], hv[("V_10M", n)]) for n in cl]),
                "ghi_wm2": np.clip(np.array([acc(n) - acc(n - 1) for n in cl]), 0, None),
                "cloud_pct": np.array([hv[("CLCT", n)] for n in cl])})
        wrote += 1
    print(f"done: {wrote} runs written ({time.time() - t0:.0f} s)")
    return rc


def inspect_dwd():
    """Print what DWD open data serves for ICON-EU now: status of the listing pages and a few file names (no data)."""
    for url in ("https://opendata.dwd.de/weather/nwp/v1/m/icon-eu/", "https://opendata.dwd.de/weather/nwp/v1/"):
        try:
            r = requests.get(url, headers=UA, timeout=60)
            print(url, r.status_code, re.findall(r'href="([^"?/][^"]*)"', r.text)[:40], flush=True)
        except requests.RequestException as e:
            print(url, "failed", type(e).__name__, flush=True)
    base = os.environ.get("DWD_PROBE", "https://opendata.dwd.de/weather/nwp/v1/m/icon-eu/")
    seen = [base]
    while len(seen) < 6:                       # walk the first sub-folders (names and counts only)
        url = seen[-1]
        try:
            r = requests.get(url, headers=UA, timeout=60)
            names = re.findall(r'href="([^"?/][^"]*)"', r.text)
            print(url, r.status_code, len(names), "entries:", names[:120], flush=True)
            sub = [n for n in names if n.endswith("/") and n != "../"]
            pick = [n for n in sub if "icon" in n.lower() and "eu" in n.lower()] or \
                   [n for n in sub if "icon" in n.lower()] or sub
            if not pick:
                break
            seen.append(url + pick[0])
        except requests.RequestException as e:
            print(url, "failed", type(e).__name__, flush=True); break
    for url in ():
        try:
            r = requests.get(url, headers=UA, timeout=60)
            names = re.findall(r'href="([^"?/][^"]*)"', r.text)
            print(url, r.status_code, len(names), "entries:", names[:6], "...", names[-3:], flush=True)
        except requests.RequestException as e:
            print(url, "failed", type(e).__name__, flush=True)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "availability"
    if cmd == "availability":
        availability()
    elif cmd == "tso":
        tso()
    elif cmd == "icon_eu":
        icon_eu(_arg("--start", "2024-01-01"))
    elif cmd == "inspect_icon":
        inspect_icon()
    elif cmd == "inspect_dwd":
        inspect_dwd()
    elif cmd == "icon_eu_dwd":
        sys.exit(icon_eu_dwd())
    elif cmd == "icon_d2_dwd":
        sys.exit(icon_eu_dwd("icon-d2", DATA_HOME / "data" / "weather_fc" / "history_icon_d2", hours=(3, 6),
                             leads=range(0, 49), keep=9, every=3))
    else:
        sys.exit(f"unknown command {cmd}")
