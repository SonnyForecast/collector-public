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

Logs print counts, run times and status only (public repo). Licences: DWD open data CC BY 4.0 (source: Deutscher
Wetterdienst); ECMWF open data CC BY 4.0 + ECMWF terms; NOAA GFS public domain; ENTSO-E A69 on the free re-use
list (cite ENTSO-E Transparency Platform). Only directory listings / HTTP HEAD are used for the availability check.

    python collect_fresh_runs.py availability [--tag 0700|1025]
    python collect_fresh_runs.py tso [--tag ...]
    python collect_fresh_runs.py icon_eu [--start 2026-02-10]   (the archive starts 10 Feb 2026)
    python collect_fresh_runs.py inspect_icon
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
    """URL of the step that covers the end of tomorrow (local) for a DWD run, or None if the run does not reach it."""
    end = (pd.Timestamp(NOW).tz_convert(TZ).normalize() + pd.Timedelta(days=2)).tz_convert("UTC")
    step = int(np.ceil((end - init) / pd.Timedelta(hours=1)))
    hh, ymdh = init.strftime("%H"), init.strftime("%Y%m%d%H")
    if model == "icon_eu":
        if (init.hour % 6 and step > 30) or step > 120:
            return None, step
        step = step if step <= 78 else int(np.ceil(step / 3) * 3)
        return (f"https://opendata.dwd.de/weather/nwp/icon-eu/grib/{hh}/t_2m/"
                f"icon-eu_europe_regular-lat-lon_single-level_{ymdh}_{step:03d}_T_2M.grib2.bz2"), step
    if model == "icon":
        if init.hour % 6 or step > (180 if init.hour in (0, 12) else 120):
            return None, step
        step = step if step <= 78 else int(np.ceil(step / 3) * 3)
        return (f"https://opendata.dwd.de/weather/nwp/icon/grib/{hh}/t_2m/"
                f"icon_global_icosahedral_single-level_{ymdh}_{step:03d}_T_2M.grib2.bz2"), step
    if model == "icon_d2":
        if step > 48:
            return None, step
        return (f"https://opendata.dwd.de/weather/nwp/icon-d2/grib/{hh}/t_2m/"
                f"icon-d2_germany_regular-lat-lon_single-level_{ymdh}_{step:03d}_2d_t_2m.grib2.bz2"), step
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
    else:
        sys.exit(f"unknown command {cmd}")
