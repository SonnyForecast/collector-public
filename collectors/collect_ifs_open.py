#!/usr/bin/env python3
"""ECMWF IFS HRES (0.25 deg) forecasts by lead time at the 37 weather points, straight from ECMWF open data
(CC BY 4.0, "Copernicus/ECMWF open data", commercial use allowed). Licence-clean replacement of the Open-Meteo
previous-runs history (data/weather_fc/history, free tier non-commercial). Added 6 Dec 2026, thread "Replace
Open-Meteo with licence-clean weather" (user: "switch from open meteo unless there is a drawback").

Same meaning as Open-Meteo's `previous_day2` (checked on real data, 6 Dec 2026): the value at valid hour t comes
from the IFS run initialised at floor6(t - 48 h) (00/06/12/18 UTC; 06/18 UTC = the "scda" stream, steps to 90 h),
lead 48-53 h. Open data is 3-hourly: wind and temperature are interpolated linearly to the hour; irradiance is the
mean of the hour ending at t, from the accumulated ssrd of the 3-h step containing it, shaped by the clear-sky cosine
of the solar zenith (so the 3-h energy is kept). A run missing from every archive (some 06/18 UTC runs of Mar 2024 –
Feb 2025) is filled from the run 6 h older at lead 54-59 h (init_utc shows the run used; published earlier, so no
look-ahead). Point = nearest 0.25 deg cell (no elevation correction: Open-Meteo
adds one to temperature, so 2 m temperature differs by a roughly constant offset per point).

  data/weather_fc/history_ifs/<point>.csv.gz   time_utc, wind100_kmh_d2, ghi_wm2_d2, temp_c_d2, init_utc,
                                                gust10_ms_d2 (from 19 Dec 2026; max gust of the 3 h holding the hour)
     (column names as data/weather_fc/history, so spot-ensemble harness/hpfc_spot_io.py reads both; lead 2 only)

Sources: data.ecmwf.int (the last ~4 days; first for `live`), the Google Cloud mirror gs://ecmwf-open-data and the AWS
mirror s3://ecmwf-forecasts (from Jan 2023; 0.25 deg from 1 Feb 2024; first for `history`; AWS throttles hard). Byte ranges of the 4 fields only (~1.3 MB each).

    python collect_ifs_open.py history [--start 2024-02-20] [--end yyyy-mm-dd]   # valid days (UTC), resumable
    python collect_ifs_open.py live                                              # valid days D-1 .. D+1 (UTC)
"""
import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
POINTS = DATA_HOME / "data" / "weather_fc" / "points.csv"
OUT = DATA_HOME / "data" / "weather_fc" / "history_ifs"
ECMWF = "https://data.ecmwf.int/forecasts"
MIRRORS = ["https://storage.googleapis.com/ecmwf-open-data", "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com"]
BASES = MIRRORS + [ECMWF]          # history: mirrors first; live: ECMWF first (set in main)
if os.environ.get("IFS_BASES"):     # e.g. a sandbox that cannot reach data.ecmwf.int
    BASES = os.environ["IFS_BASES"].split(",")
PARAMS = ("100u", "100v", "2t", "ssrd")
OPT = ("10fg",)                   # 19 Dec 2026: 10 m gust, max over the 3 h before the step; optional (empty if absent)
LEAD_H = 48                       # previous_day2
WORKERS = int(os.environ.get("IFS_WORKERS", 8))
S = requests.Session()
S.headers["User-Agent"] = "collector-public weather (github.com/SonnyForecast/collector-public)"


def _get(u, **kw):
    for k in range(7):
        try:
            r = S.get(u, timeout=(10, 120), **kw)
        except requests.RequestException:
            time.sleep(2 ** k); continue
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(2 ** k); continue
        return r
    return None


def _run_paths(init: datetime, step: int) -> list[str]:
    """06/18 UTC runs were the "scda" stream (to 90 h) and are "oper" since ~May 2026: try both."""
    streams = ["scda", "oper"] if init.hour in (6, 18) else ["oper"]
    return [f"{init:%Y%m%d}/{init:%H}z/ifs/0p25/{s}/{init:%Y%m%d%H}0000-{step}h-{s}-fc" for s in streams]


def fetch_step(init: datetime, step: int, params, lat, lon, opt=()):
    """{param: values at the points} for one run and step, or None when no source has it. `opt` params are added when
    the file has them."""
    import eccodes
    for base, path in [(b, p) for b in BASES for p in _run_paths(init, step)]:   # GCS lacks some scda runs; AWS has them
        r = _get(f"{base}/{path}.index")
        if r is None or r.status_code != 200:
            continue
        idx = [json.loads(l) for l in r.text.splitlines() if l.strip()]
        out = {}
        for rec in idx:
            if rec.get("param") not in (*params, *opt) or rec.get("levtype", "sfc") != "sfc" or rec["param"] in out:
                continue
            a, n = rec["_offset"], rec["_length"]
            g = _get(f"{base}/{path}.grib2", headers={"Range": f"bytes={a}-{a + n - 1}"})
            if g is None or g.status_code not in (200, 206):
                break
            h = eccodes.codes_new_from_message(g.content)
            ni, nj = eccodes.codes_get(h, "Ni"), eccodes.codes_get(h, "Nj")
            la1 = eccodes.codes_get(h, "latitudeOfFirstGridPointInDegrees")
            lo1 = eccodes.codes_get(h, "longitudeOfFirstGridPointInDegrees")
            v = eccodes.codes_get_values(h).reshape(nj, ni)
            eccodes.codes_release(h)
            j = np.rint((la1 - lat) / 0.25).astype(int)
            i = np.rint((lon - lo1) / 0.25).astype(int) % ni
            out[rec["param"]] = v[j, i]
        if all(p in out for p in params):
            return out
    return None


def _cosz(ts: pd.DatetimeIndex, lat, lon):
    """cos(solar zenith), clipped at 0, for UTC times x points (NOAA approximation)."""
    doy = ts.dayofyear.values[:, None]
    hr = (ts.hour + ts.minute / 60).values[:, None]
    g = 2 * np.pi / 365 * (doy - 1 + (hr - 12) / 24)
    decl = (0.006918 - 0.399912 * np.cos(g) + 0.070257 * np.sin(g) - 0.006758 * np.cos(2 * g)
            + 0.000907 * np.sin(2 * g) - 0.002697 * np.cos(3 * g) + 0.00148 * np.sin(3 * g))
    eqt = 229.18 * (0.000075 + 0.001868 * np.cos(g) - 0.032077 * np.sin(g) - 0.014615 * np.cos(2 * g)
                    - 0.040849 * np.sin(2 * g))
    ha = np.radians(((hr * 60 + eqt + 4 * lon[None, :]) / 4) - 180)
    la = np.radians(lat[None, :])
    return np.clip(np.sin(la) * np.sin(decl) + np.cos(la) * np.cos(decl) * np.cos(ha), 0, None)


def run_values(init: datetime, lat, lon, lead: int = LEAD_H):
    """Hourly values at valid t = init+lead .. init+lead+5 h for one run, or None. Steps lead−3 (ssrd), lead, +3, +6."""
    steps = [lead - 3, lead, lead + 3, lead + 6]
    with ThreadPoolExecutor(4) as ex:
        got = list(ex.map(lambda s: fetch_step(init, s, ("ssrd",) if s == lead - 3 else PARAMS, lat, lon,
                                               () if s == lead - 3 else OPT), steps))
    if any(g is None for g in got):
        return None
    st = dict(zip(steps, got))
    rows = []
    # minute grid for the clear-sky shape of each 3-h ssrd interval
    for k in range(6):
        t = init + timedelta(hours=lead + k)
        s0 = lead + 3 * (k // 3); s1 = s0 + 3; w = (k % 3) / 3
        u = (1 - w) * st[s0]["100u"] + w * st[s1]["100u"]
        v = (1 - w) * st[s0]["100v"] + w * st[s1]["100v"]
        tc = (1 - w) * st[s0]["2t"] + w * st[s1]["2t"] - 273.15
        # hour ending at t lies in the ssrd interval (a, a+3] with a = the step at or before t-1h
        a = lead - 3 + 3 * ((k + 2) // 3)
        e3 = (st[a + 3]["ssrd"] - st[a]["ssrd"]) / 10800.0               # mean W/m2 over the 3 h
        ta = init + timedelta(hours=a)
        mins3 = pd.date_range(ta, periods=180, freq="min", tz="UTC") + pd.Timedelta(seconds=30)
        cz = _cosz(mins3, lat, lon)
        hour_idx = (k - (a - lead)) - 1                                  # 0..2: which hour of the interval ends at t
        tot = cz.sum(0); part = cz[60 * hour_idx:60 * (hour_idx + 1)].sum(0)
        frac = np.where(tot > 0, part / np.where(tot > 0, tot, 1) * 3, 0.0)
        ghi = np.clip(e3 * frac, 0, None)
        fg = st[a + 3].get("10fg")                     # max gust of the 3 h (a, a+3] holding the hour ending at t
        rows.append(pd.DataFrame({"point_i": range(len(lat)), "time_utc": t.replace(tzinfo=None),
                                  "wind100_kmh_d2": np.round(np.hypot(u, v) * 3.6, 2),
                                  "ghi_wm2_d2": np.round(ghi, 1), "temp_c_d2": np.round(tc, 2),
                                  "init_utc": init.replace(tzinfo=None),
                                  "gust10_ms_d2": np.round(fg, 2) if fg is not None else np.nan}))
    return pd.concat(rows)


def collect(inits, pts):
    lat, lon = pts.lat.to_numpy(float), pts.lon.to_numpy(float)
    OUT.mkdir(parents=True, exist_ok=True)
    have = None                                   # valid hours stored at every point (a run is done when its 6 are)
    for p in pts.point:
        f = OUT / f"{p}.csv.gz"
        s = set(pd.read_csv(f, usecols=["time_utc"]).time_utc.astype(str)) if f.exists() else set()
        have = s if have is None else have & s
    todo = [i for i in inits if not all(f"{i + timedelta(hours=LEAD_H + k):%Y-%m-%d %H:%M:%S}" in have for k in range(6))]
    print(f"{len(inits)} runs in range, {len(todo)} to fetch", flush=True)
    t0, new, miss = time.time(), [], []
    max_min = float(os.environ.get("IFS_MAX_MIN", 300))

    def one(i):
        d = run_values(i, lat, lon)
        if d is None:     # run not in any archive (some 06/18 UTC "scda" runs of 2024-25): the run 6 h older at
            d = run_values(i - timedelta(hours=6), lat, lon, LEAD_H + 6)   # lead 54-59 h (earlier, so no look-ahead)
            if d is not None:
                print(f"  {i:%Y-%m-%d %H}z missing: filled from the {i - timedelta(hours=6):%H}z run, lead 54-59 h", flush=True)
        return i, d
    with ThreadPoolExecutor(max(1, WORKERS // 4)) as ex:
        for n, (i, d) in enumerate(ex.map(one, todo)):
            (miss.append(i) if d is None else new.append(d))
            if n % 40 == 0:
                print(f"  {i:%Y-%m-%d %H}z  {n + 1}/{len(todo)}  {time.time() - t0:.0f}s", flush=True)
            if len(new) >= 200 or (n == len(todo) - 1 and new):
                _write(new, pts); new = []
            if (time.time() - t0) / 60 > max_min:
                print("time limit reached; resume on the next run", flush=True); break
    if new:
        _write(new, pts)
    if miss:
        print("runs not found:", ", ".join(f"{i:%Y-%m-%d %H}z" for i in miss[:20]), "..." if len(miss) > 20 else "")
    return 0


def _write(parts, pts):
    d = pd.concat(parts)
    for k, p in enumerate(pts.point):
        f = OUT / f"{p}.csv.gz"
        x = d[d.point_i == k].drop(columns="point_i")
        if f.exists():
            x = pd.concat([pd.read_csv(f), x.astype({"time_utc": str, "init_utc": str})])
        x["time_utc"] = pd.to_datetime(x.time_utc, format="ISO8601").dt.strftime("%Y-%m-%d %H:%M:%S")
        x["init_utc"] = pd.to_datetime(x.init_utc, format="ISO8601").dt.strftime("%Y-%m-%d %H:%M:%S")
        x = x.drop_duplicates("time_utc", keep="last").sort_values("time_utc")
        x.to_csv(f, index=False, compression={"method": "gzip", "mtime": 0})
    print(f"  written {len(d) // len(pts)} hours", flush=True)


def inits_for(valid_start: date, valid_end: date):
    """Runs feeding the valid hours of the UTC days valid_start .. valid_end at lead 48 h."""
    a = datetime.combine(valid_start, datetime.min.time(), timezone.utc) - timedelta(hours=LEAD_H)
    b = datetime.combine(valid_end, datetime.min.time(), timezone.utc) + timedelta(hours=18 - LEAD_H)
    now = datetime.now(timezone.utc) - timedelta(hours=7)          # runs are complete ~7 h after init (scda ~6 h)
    return [t.to_pydatetime() for t in pd.date_range(a, min(b, now), freq="6h")]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["history", "live"])
    ap.add_argument("--start", default="2024-02-20")
    ap.add_argument("--end", default=None)
    a = ap.parse_args()
    pts = pd.read_csv(POINTS)
    today = datetime.now(timezone.utc).date()
    global BASES
    if a.mode == "live":
        if not os.environ.get("IFS_BASES"):
            BASES = [ECMWF] + MIRRORS
        s, e = today - timedelta(days=1), today + timedelta(days=2)
    else:
        s = date.fromisoformat(a.start); e = date.fromisoformat(a.end) if a.end else today + timedelta(days=2)
    return collect(inits_for(s, e), pts)


if __name__ == "__main__":
    sys.exit(main())
