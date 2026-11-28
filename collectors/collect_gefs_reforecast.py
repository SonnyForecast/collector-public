#!/usr/bin/env python3
"""NOAA GEFSv12 reforecast history (2000–2019) at the spot-forecast weather points and regions, for training years
before the ECMWF ENS archive (dynamical.org, from 15 Oct 2020). Source: AWS open data bucket noaa-gefs-retrospective
(NOAA, no restrictions on use), GEFSv12/reforecast/<yyyy>/<yyyymmdd>00/<member>/Days:1-10/<var>_<init>_<member>.grib2,
0.25° global, 3-hourly. Daily 00 UTC runs with 5 members (c00, p01–p04); kept: the control member c00 (env
GEFS_MEMBERS for more).

Only the GRIB messages needed are downloaded (byte ranges from the .idx files): lead times LEADS (default 45–96 h,
3-hourly: the delivery day of a run made two days before, as the 07:00 lead-2 inputs, and of a run three days before,
as the D−2 issue), variables 100 m wind (u, v), 2 m temperature, downward short-wave radiation. GEFS stores the
radiation as the mean since the last 6-hourly reset, i.e. over 3 h at leads 3, 9, 15 … and over 6 h at leads 6, 12 …;
it is converted to the mean over the 3 h ending at each step (as the ECMWF ENS history): A3(L) = 2·A6(L) − A3(L−3).

Stored in HPFC-data data/weather_fc/history_gefs_rf/ (same layout as history_ens):
  points/<point>/<yyyy-mm>.csv.gz    nearest grid cell: init_utc, lead_h, valid_utc, wind100_ms_ctl, ghi_wm2_ctl,
                                     temp_c_ctl (+ _mean/_sd when several members are kept)
  regions/<region>/<yyyy-mm>.csv.gz  country / sub-region averages (cos-latitude weights, regions of the ENS
                                     collector): wind_cf_ctl (power curve of the cell winds), ghi_wm2_ctl, temp_c_ctl
Attribution: NOAA NCEP GEFSv12 reforecast (Hamill et al. 2022), via the NOAA Open Data Dissemination program.

  python collect_gefs_reforecast.py history [--start 2015-01-01] [--end 2019-12-31]
Resumable by month (months stored for every point and region are skipped); stops after GEFS_RF_MAX_MIN minutes.
"""
import io
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collect_ecmwf_ens_history import BOX, region_weights, power_curve  # noqa: E402  (same regions as the ENS history)

B = "https://noaa-gefs-retrospective.s3.amazonaws.com"
DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
POINTS = DATA_HOME / "data" / "weather_fc" / "points.csv"
OUT = DATA_HOME / "data" / "weather_fc" / "history_gefs_rf"
LEADS = [int(x) for x in os.environ.get("GEFS_RF_LEADS", ",".join(str(h) for h in range(45, 97, 3))).split(",")]
MEMBERS = os.environ.get("GEFS_MEMBERS", "c00").split(",")
MAX_MIN = float(os.environ.get("GEFS_RF_MAX_MIN", 300))
THREADS = int(os.environ.get("GEFS_RF_THREADS", 16))
# file, GRIB variable, level text in the .idx line
FIELDS = {"u": ("ugrd_hgt", "UGRD", "100 m above ground"), "v": ("vgrd_hgt", "VGRD", "100 m above ground"),
          "temp": ("tmp_2m", "TMP", "2 m above ground"), "ghi": ("dswrf_sfc", "DSWRF", "surface")}
NLAT, NLON = 721, 1440
S = requests.Session()


def url(init, member, fname):
    d = init.strftime("%Y%m%d%H")
    return f"{B}/GEFSv12/reforecast/{init:%Y}/{d}/{member}/Days:1-10/{fname}_{d}_{member}.grib2"


def get(u, headers=None, tries=5):
    for k in range(tries):
        try:
            r = S.get(u, headers=headers, timeout=120)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.content
        except Exception:
            if k == tries - 1:
                raise
            time.sleep(2 * (k + 1))


def ranges(idx_text, var, level, leads):
    """{lead: (start, end)} byte ranges of the messages for var at level and the given forecast hours."""
    lines = [l.split(":") for l in idx_text.strip().splitlines()]
    out = {}
    for n, l in enumerate(lines):
        if l[3] != var or l[4] != level:
            continue
        m = re.match(r"(\d+) hour fcst|(\d+)-(\d+) hour ave fcst", l[5])
        if not m:
            continue
        h = int(m.group(1) or m.group(3))
        span = int(m.group(3)) - int(m.group(2)) if m.group(3) else 0
        if h in leads or (var == "DSWRF" and h + 3 in leads):
            end = int(lines[n + 1][1]) - 1 if n + 1 < len(lines) else ""
            out[h] = (int(l[1]), end, span)
    return out


def decode(buf):
    """Field cropped to the BOX (lat rows IB, lon columns JB, west to east)."""
    import eccodes
    g = eccodes.codes_new_from_message(buf)
    try:
        v = eccodes.codes_get_values(g).reshape(NLAT, NLON)
    finally:
        eccodes.codes_release(g)
    return v[IB][:, JB].astype("float32")


def fetch_field(init, member, key):
    fname, var, level = FIELDS[key]
    u = url(init, member, fname)
    idx = get(u + ".idx")
    if idx is None:
        return None
    if os.environ.get("GEFS_RF_DEBUG") and key in ("ghi", "u"):
        print(key, init, "\n".join(idx.decode().splitlines()[14:20]), flush=True)
    rg = ranges(idx.decode(), var, level, LEADS)
    out = {}
    for h, (a, b, span) in rg.items():
        out[h] = (decode(get(u, headers={"Range": f"bytes={a}-{b}"})), span)
    return out


LAT = 90 - 0.25 * np.arange(NLAT)
LON = np.where(0.25 * np.arange(NLON) > 180, 0.25 * np.arange(NLON) - 360, 0.25 * np.arange(NLON))
IB = np.where((LAT <= BOX["lat"][0]) & (LAT >= BOX["lat"][1]))[0]
JB = np.where((LON >= BOX["lon"][0]) & (LON <= BOX["lon"][1]))[0]
JB = JB[np.argsort(LON[JB])]
BLAT, BLON = LAT[IB], LON[JB]


def one_init(init, pts_idx, W):
    """Rows for one init (control or member mean) or None if the run is missing."""
    fields = {}
    for m in MEMBERS:
        res = {}
        for key in FIELDS:
            f = fetch_field(init, m, key)
            if f is None:
                return None
            res[key] = f
        fields[m] = res
    leads = [h for h in LEADS if all(h in fields[m][k] for m in MEMBERS for k in FIELDS)]
    base = {"init_utc": np.repeat(init.strftime("%Y-%m-%d %H:%M"), len(leads)), "lead_h": leads,
            "valid_utc": [(init + pd.Timedelta(hours=h)).strftime("%Y-%m-%d %H:%M") for h in leads]}
    per_m = {}
    for m in MEMBERS:
        f = fields[m]
        ws = np.stack([np.hypot(f["u"][h][0], f["v"][h][0]) for h in leads])
        tc = np.stack([f["temp"][h][0] - 273.15 for h in leads])
        gh = []
        for h in leads:                      # 3-h mean ending at h from the since-reset means
            a, span = f["ghi"][h]
            if span == 6:
                prev = f["ghi"].get(h - 3)
                a = 2 * a - prev[0] if prev is not None and prev[1] == 3 else np.full_like(a, np.nan)
            elif span != 3:
                a = np.full_like(a, np.nan)
            gh.append(np.maximum(a, 0))
        per_m[m] = {"wind100_ms": ws, "ghi_wm2": np.stack(gh), "temp_c": tc}
    prow = {}
    for p, (i, j) in pts_idx.items():
        d = dict(base)
        for k in ("wind100_ms", "ghi_wm2", "temp_c"):
            x = np.stack([per_m[m][k][:, i, j] for m in MEMBERS], axis=1)
            d[f"{k}_ctl"] = x[:, 0]
            if len(MEMBERS) > 1:
                d[f"{k}_mean"], d[f"{k}_sd"] = x.mean(axis=1), x.std(axis=1)
        prow[p] = pd.DataFrame(d)
    rrow = {}
    sub = {m: {"wind_cf": power_curve(per_m[m]["wind100_ms"]), "ghi_wm2": per_m[m]["ghi_wm2"],
               "temp_c": per_m[m]["temp_c"]} for m in MEMBERS}
    for r, w in W.items():
        d = dict(base)
        for k in ("wind_cf", "ghi_wm2", "temp_c"):
            x = np.stack([np.einsum("lij,ij->l", np.nan_to_num(sub[m][k]), w) for m in MEMBERS], axis=1)
            d[f"{k}_ctl"] = x[:, 0]
            if len(MEMBERS) > 1:
                d[f"{k}_mean"], d[f"{k}_sd"] = x.mean(axis=1), x.std(axis=1)
        rrow[r] = pd.DataFrame(d)
    return prow, rrow


def write(path, df):
    path.parent.mkdir(parents=True, exist_ok=True)
    df = df.sort_values(["init_utc", "lead_h"])
    num = df.select_dtypes("number").columns.drop("lead_h")
    df[num] = df[num].round(4)
    df.to_csv(path, index=False, compression={"method": "gzip", "mtime": 0})


def history(start, end):
    t0 = time.time()
    pts = pd.read_csv(POINTS)
    pts_idx = {p.point: (int(np.abs(BLAT - p.lat).argmin()), int(np.abs(BLON - p.lon).argmin())) for p in pts.itertuples()}
    W = region_weights(BLAT, BLON)
    months = pd.period_range(pd.Timestamp(start), pd.Timestamp(end), freq="M")
    for mo in months:
        names = [f"points/{p}" for p in pts_idx] + [f"regions/{r}" for r in W]
        if all((OUT / n / f"{mo}.csv.gz").exists() for n in names):
            continue
        if (time.time() - t0) / 60 > MAX_MIN:
            print("time budget reached before", mo, flush=True); break
        inits = pd.date_range(max(mo.start_time, pd.Timestamp(start)), min(mo.end_time.normalize(), pd.Timestamp(end)),
                              freq="D")
        tm = time.time()
        with ThreadPoolExecutor(THREADS) as ex:
            res = list(ex.map(lambda d: (d, one_init(d, pts_idx, W)), inits))
        ok = [(d, r) for d, r in res if r is not None]
        miss = [str(d.date()) for d, r in res if r is None]
        if not ok:
            print(mo, "no runs", flush=True); continue
        for p in pts_idx:
            write(OUT / "points" / p / f"{mo}.csv.gz", pd.concat([r[0][p] for _, r in ok]))
        for rg in W:
            write(OUT / "regions" / rg / f"{mo}.csv.gz", pd.concat([r[1][rg] for _, r in ok]))
        print(f"{mo}: {len(ok)} runs, missing {miss or 'none'}, {time.time() - tm:.0f} s "
              f"(total {(time.time() - t0) / 60:.0f} min)", flush=True)


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0] != "history":
        sys.exit(__doc__)
    st = a[a.index("--start") + 1] if "--start" in a else "2015-01-01"
    en = a[a.index("--end") + 1] if "--end" in a else "2019-12-31"
    history(st, en)
