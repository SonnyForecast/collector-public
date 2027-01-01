#!/usr/bin/env python3
"""High-resolution morning weather runs, added 7 Dec 2026 (probe: probes/hires_weather_probe.py).

  arrival     when each run of DWD ICON-D2, MeteoSwiss ICON-CH2, Meteo-France AROME and ECMWF AIFS was really
              published (complete up to the step that ends D+1 local), for the runs of the last ~24 h
              -> data/weather_fc/availability_hires/<yyyy-mm>.csv (one row per check x source x run).
              Sources keep runs ~24 h (DWD, MeteoSwiss) or longer; a daily check after 11:00 UTC sees every morning run.
  om_history  point history of exact single runs from the Open-Meteo single-runs archive (from 2 Apr 2026), at the
              37 weather points, for the morning runs (see RUNS) ->
              data/weather_fc/history_om_runs/<model>/<point>/<yyyy>.csv.gz
              (init_utc, lead_h, valid_utc, temp_c, wind10_ms, wind100_ms, ghi_wm2, cloud_pct).
              RESEARCH ONLY: Open-Meteo free tier is non-commercial; operational use must read the same model from the
              official open-data source (DWD / MeteoSwiss / Meteo-France / ECMWF, all reusable commercially with
              attribution). Resumable; stops at --max-calls (free tier 10,000 calls a day; one point = one call).
              ghi_wm2 = Open-Meteo shortwave_radiation = mean of the hour ENDING at valid_utc. Wind in m/s.
              Points outside a model's domain come back empty and are skipped.

  aifs_history  ECMWF AIFS single (0.25 deg) 00 UTC runs straight from ECMWF open data (CC BY 4.0, commercial use
              allowed; Google Cloud mirror from 25 Feb 2025, data.ecmwf.int for the last days), steps 18-54 h
              (6-hourly; they cover delivery day D+1 local), nearest 0.25 deg cell at the 37 points ->
              data/weather_fc/history_aifs/<point>.csv.gz (init_utc, lead_h, valid_utc, temp_c, wind100_ms,
              ssrd_jm2 = accumulated since the run start, tcc = as in the file). Resumable; licence-clean.

Public log: counts, run times and status only.

    python collect_hires_weather.py arrival
    python collect_hires_weather.py aifs_history [--start 2025-03-01] [--max-runs 400]
    python collect_hires_weather.py arome_official [--days 2]   (Meteo-France AROME 0.025, 03 UTC runs)
    python collect_hires_weather.py ch2_official     (MeteoSwiss ICON-CH2 control, 00/06 UTC runs of the last 24 h)
    python collect_hires_weather.py om_history [--start 2026-04-02] [--end yyyy-mm-dd] [--max-calls 8500]
                                               [--models icon_d2,aifs,...]
"""
import json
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
WX = DATA_HOME / "data" / "weather_fc"
UA = {"User-Agent": "collector-public/hires-weather (research)"}
NOW = datetime.now(timezone.utc).replace(microsecond=0)
TZ = "Europe/Zurich"

# model key -> (Open-Meteo id, init hours UTC that a CH run can use; measured 7 Dec 2026, see arrival)
RUNS = {
    "icon_d2": ("icon_d2", (3, 6)),                      # 06Z complete ~07:02 UTC; 03Z for summer 09:00
    "icon_ch2": ("meteoswiss_icon_ch2", (0, 6)),         # 00Z ~02:45 UTC; 06Z ~08:46+ UTC (10:55 in winter)
    "arome": ("meteofrance_arome_france", (3,)),         # 0.025 deg: all variables (HD 0.01 has no radiation);
                                                         # 03Z ~05:33 UTC, 06Z ~10:53-11:23 UTC (too late)
    "aifs": ("ecmwf_aifs025_single", (0,)),              # 00Z ~06:00 UTC; 06Z ~12:00 UTC (too late)
    # Added 18 Dec 2026 for DE, AT, CH, IT, FR. Run hours are first guesses; arrival is not measured yet.
    "harmonie": ("knmi_harmonie_arome_europe", (3,)),     # KNMI 5.5 km; 03Z lands ~2h36 after init, CC BY 4.0; KNMI itself keeps only 72 h
    "icon_2i": ("italia_meteo_arpae_icon_2i", (0,)),     # ItaliaMeteo-ARPAE ~2 km, Italy + Mediterranean, 00/12Z
    "arpege": ("meteofrance_arpege_europe", (0,)),       # Meteo-France 0.1 deg Europe, Licence Ouverte 2.0
}
OM_DEFAULT = ["icon_d2", "icon_ch2", "arome", "harmonie", "icon_2i", "arpege"]  # AIFS: official ECMWF open data
                                                                                  # instead (aifs_history)
OM = "https://single-runs-api.open-meteo.com/v1/forecast"
OM_VARS = {"temperature_2m": "temp_c", "wind_speed_10m": "wind10_ms", "wind_speed_100m": "wind100_ms",
           "shortwave_radiation": "ghi_wm2", "cloud_cover": "cloud_pct",
           "wind_gusts_10m": "gust10_ms"}       # gusts added 19 Dec 2026 (runs stored before have no gust column)
COLS = ["init_utc", "lead_h", "valid_utc"] + list(OM_VARS.values())


EXTRA_POINTS = Path(__file__).resolve().parent.parent / "points" / "extra_points.csv"


def _points(extra: bool = True):
    """The 37 weather points of HPFC-data points.csv, plus (18 Dec 2026, PV / per-country MW work) the extra points of
    this repo's points/extra_points.csv (BE, NL, DK, Nordics, Baltics, CEE/SEE, ES, PT, offshore). Point names don't
    overlap, so the existing points' files are unchanged; new points get their own files."""
    pts = pd.read_csv(WX / "points.csv")
    if extra and EXTRA_POINTS.exists():
        x = pd.read_csv(EXTRA_POINTS)
        pts = pd.concat([pts, x[~x.point.isin(pts.point)]], ignore_index=True)
    return pts


def _arg(name, default=None):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


def _end_step(init):
    """Hours from init to the end of D+1 local, where D = the local date of the init."""
    end = (init.tz_convert(TZ).normalize() + pd.Timedelta(days=2)).tz_convert("UTC")
    return int((end - init) / pd.Timedelta(hours=1))


# ------------------------------------------------------------------ arrival times
def _lm(url):
    try:
        r = requests.head(url, headers=UA, timeout=30, allow_redirects=True)
        if r.status_code == 200 and r.headers.get("Last-Modified"):
            return 1, pd.Timestamp(r.headers["Last-Modified"]).tz_convert("UTC")
        return (0 if r.status_code in (403, 404) else -1), None
    except requests.RequestException:
        return -1, None


def _arr_dwd(init):
    step = min(48, _end_step(init))
    u = (f"https://opendata.dwd.de/weather/nwp/v1/m/icon-d2/p/T_2M/r/{init:%Y-%m-%dT%H}%3A00/s/PT{step:03d}H00M.grib2")
    ok, t = _lm(u)
    return [("icon_d2", step, ok, t)]


def _arr_stac(init, src="icon_ch2"):
    """MeteoSwiss ICON-CH2 control T_2M items of this run: complete when the item for the needed horizon exists;
    time = latest 'created' among items up to that horizon."""
    every, cap = (6, 999) if src == "icon_ch2" else (3, 33)              # icon_ch1: 3-hourly, horizon 33 h
    if init.hour % every:
        return []
    step = min(_end_step(init), cap)
    feats, body = [], {"collections": [f"ch.meteoschweiz.ogd-forecasting-{src.replace('_', '-')}"],
                       "forecast:reference_datetime": f"{init:%Y-%m-%dT%H}:00:00Z", "forecast:variable": "T_2M",
                       "forecast:perturbed": False, "limit": 100}
    url = "https://data.geo.admin.ch/api/stac/v1/search"
    try:
        for _ in range(5):
            r = requests.post(url, json=body, headers=UA, timeout=60)
            if not r.ok:
                return [(src, step, -1, None)]
            j = r.json()
            feats += j.get("features", [])
            nxt = [ln for ln in j.get("links", []) if ln.get("rel") == "next"]
            if not nxt:
                break
            url, body = nxt[0]["href"], nxt[0].get("body", body)
    except (requests.RequestException, ValueError):
        return [(src, step, -1, None)]
    hz = {pd.Timedelta(f["properties"]["forecast:horizon"].replace("P", "").replace("DT", "D ").replace("H", "h")
                       .replace("M", "m").replace("S", "s")) / pd.Timedelta(hours=1): f for f in feats
          if "forecast:horizon" in f.get("properties", {})}       # some STAC items come without it (19 Dec 2026)
    need = [h for h in hz if h <= step]
    if step not in hz:
        return [(src, step, 0, None)]
    return [(src, step, 1, max(pd.Timestamp(hz[h]["properties"]["created"]) for h in need))]


def _arr_stac_ch1(init):
    return _arr_stac(init, "icon_ch1")


def _arr_arome(init):
    """AROME 0.01 (SP1) and 0.025 (SP1) files on Meteo-France's open-data bucket (Last-Modified of the file that
    holds the needed step). File names as listed by the data.gouv.fr datasets."""
    if init.hour not in (0, 3, 6, 12, 18):
        return []
    step = _end_step(init)
    if step > 51:
        return []
    base = "https://meteofrance-pnt.s3.rbx.io.cloud.ovh.net/pnt"
    iso = f"{init:%Y-%m-%dT%H}:00:00Z"
    out = []
    ok, t = _lm(f"{base}/{iso}/arome/001/SP1/arome__001__SP1__{step:02d}H__{iso}.grib2")
    out.append(("arome_001", step, ok, t))
    blocks = [(0, 6), (7, 12), (13, 18), (19, 24), (25, 30), (31, 36), (37, 42), (43, 48), (49, 51)]
    a, b = next(x for x in blocks if x[0] <= step <= x[1])
    ok, t = _lm(f"{base}/{iso}/arome/0025/SP1/arome__0025__SP1__{a:02d}H{b:02d}H__{iso}.grib2")
    out.append(("arome_0025", step, ok, t))
    return out


def _arr_ecmwf(init):
    if init.hour % 6:
        return []
    d, hh = init.strftime("%Y%m%d"), init.strftime("%H")
    out = []
    for src, path, typ in (("aifs", "aifs-single/0p25/oper", "oper-fc"), ("aifs_ens", "aifs-ens/0p25/enfo", "enfo-pf"),
                           ("ifs_hres", "ifs/0p25/oper" if init.hour in (0, 12) else "ifs/0p25/scda",
                            "oper-fc" if init.hour in (0, 12) else "scda-fc")):
        step = int(-(-_end_step(init) // 6) * 6)
        ok, t = _lm(f"https://data.ecmwf.int/forecasts/{d}/{hh}z/{path}/{d}{hh}0000-{step}h-{typ}.index")
        out.append((src, step, ok, t))
    return out


def arrival():
    t0 = pd.Timestamp(NOW).floor("3h")
    rows = []
    for k in range(1, 10):                                   # runs of the last ~27 h
        init = t0 - pd.Timedelta(hours=3 * k)
        for fn in (_arr_dwd, _arr_stac, _arr_stac_ch1, _arr_arome, _arr_ecmwf):
            for src, step, ok, t in fn(init):
                rows.append(dict(check_utc=NOW.strftime("%Y-%m-%d %H:%M:%S"), source=src,
                                 init_utc=init.strftime("%Y-%m-%d %H:%M"), step_h=step, available=ok,
                                 complete_utc=t.strftime("%Y-%m-%d %H:%M:%S") if t is not None else "",
                                 delay_h=round((t - init) / pd.Timedelta(hours=1), 2) if t is not None else None))
    d = pd.DataFrame(rows)
    f = WX / "availability_hires" / f"{NOW:%Y-%m}.csv"
    f.parent.mkdir(parents=True, exist_ok=True)
    if f.exists():
        d = pd.concat([pd.read_csv(f), d]).drop_duplicates(["source", "init_utc"], keep="last")
    d.sort_values(["source", "init_utc"]).to_csv(f, index=False)
    new = pd.DataFrame(rows)
    print(f"arrival check {NOW:%Y-%m-%d %H:%M} UTC: {len(new)} rows, {int((new.available == -1).sum())} failed")
    for r in new[new.available == 1].sort_values(["source", "init_utc"]).itertuples():
        print(f"  {r.source:10s} {r.init_utc}Z step {r.step_h:2d}: complete {r.complete_utc} UTC (+{r.delay_h} h)")


# ------------------------------------------------------------------ Open-Meteo single-runs history (research only)
def _done(model):
    seen = set()
    for f in (WX / "history_om_runs" / model).glob("*/*.csv.gz"):
        seen |= {(f.parent.name, x) for x in pd.read_csv(f, usecols=["init_utc"]).init_utc.unique()}
    return seen


def _empty(model):
    f = WX / "history_om_runs" / model / "_outside_domain.csv"
    return set(pd.read_csv(f).point) if f.exists() else set()


def om_history():
    start = pd.Timestamp(_arg("--start", "2026-04-02"), tz="UTC")
    last_ok = pd.Timestamp(NOW).floor("D") - pd.Timedelta(days=1)       # the archive lags; yesterday is safe
    end = min(pd.Timestamp(_arg("--end"), tz="UTC") if _arg("--end") else last_ok, last_ok)
    max_calls = int(_arg("--max-calls", "8500"))
    models = (_arg("--models") or ",".join(OM_DEFAULT)).split(",")
    pts = _points()
    sess, calls, t0 = requests.Session(), 0, time.time()
    for m in models:
        om_id, hours = RUNS[m]
        done, outside = _done(m), _empty(m)
        todo = [(p, d + pd.Timedelta(hours=h)) for d in pd.date_range(start, end, freq="D") for h in hours
                for p in pts.itertuples() if p.point not in outside]
        todo = [(p, i) for p, i in todo if (p.point, i.strftime("%Y-%m-%d %H:%M")) not in done]
        print(f"{m}: {len(todo)} point-runs to fetch ({len(outside)} points outside the domain)", flush=True)
        buf, miss, n400, nok = {}, set(), 0, 0
        for p, init in todo:
            if n400 >= 20 and nok == 0:                  # wrong model id or run hour: stop wasting the call budget
                print(f"  {m}: first 20 calls all answered 400; check the Open-Meteo id / run hours", flush=True)
                break
            if calls >= max_calls:
                break
            if p.point in miss:
                continue
            for k in range(4):
                try:
                    r = sess.get(OM, params=dict(latitude=p.lat, longitude=p.lon, hourly=",".join(OM_VARS),
                                                 models=om_id, run=init.strftime("%Y-%m-%dT%H:%M"), timezone="GMT",
                                                 forecast_hours=min(60, _end_step(init) + 1), wind_speed_unit="ms"),
                                 headers=UA, timeout=90)
                    calls += 1
                    if r.status_code == 429:
                        time.sleep(65 * (k + 1)); continue
                    break
                except requests.RequestException:
                    time.sleep(10)
            else:
                print("  giving up on this model for today (rate limit / network)"); break
            if r.status_code == 400:                      # run not in the archive
                n400 += 1
                continue
            nok += r.ok
            if not r.ok:
                continue
            h = pd.DataFrame(r.json().get("hourly", {}))
            if h.empty or h.drop(columns="time").notna().sum().sum() == 0:
                miss.add(p.point)
                continue
            h = h.rename(columns=OM_VARS)
            h["valid_utc"] = pd.to_datetime(h.time)
            h["init_utc"] = init.strftime("%Y-%m-%d %H:%M")
            h["lead_h"] = ((h.valid_utc - init.tz_localize(None)) / pd.Timedelta(hours=1)).astype(int)
            h["valid_utc"] = h.valid_utc.dt.strftime("%Y-%m-%d %H:%M")
            for c in COLS:
                if c not in h:
                    h[c] = None
            buf.setdefault((p.point, init.year), []).append(h[COLS])
            if calls % 500 == 0:
                print(f"  {calls} calls ({time.time() - t0:.0f} s)", flush=True)
            time.sleep(0.12)                                   # < 600 calls / minute
        for (pt, yr), parts in buf.items():
            f = WX / "history_om_runs" / m / pt / f"{yr}.csv.gz"
            f.parent.mkdir(parents=True, exist_ok=True)
            d = pd.concat(parts)
            if f.exists():
                d = pd.concat([pd.read_csv(f), d])
            d.drop_duplicates(["init_utc", "lead_h"]).sort_values(["init_utc", "lead_h"]).to_csv(f, index=False)
        if miss:
            f = WX / "history_om_runs" / m / "_outside_domain.csv"
            f.parent.mkdir(parents=True, exist_ok=True)
            pd.DataFrame({"point": sorted(miss | outside)}).to_csv(f, index=False)
        n = sum(len(v) for v in buf.values())
        print(f"{m}: stored {n} point-runs; {len(miss)} new points outside the domain", flush=True)
        if calls >= max_calls:
            print(f"call budget reached ({calls}); resumes next run")
            break
    print(f"done: {calls} calls, {time.time() - t0:.0f} s")


# ------------------------------------------------------------------ Open-Meteo Previous Runs archive (RESEARCH ONLY)
OM_PREV = "https://previous-runs-api.open-meteo.com/v1/forecast"
PREV_VARS = {"temperature_2m": "temp_c", "wind_speed_10m": "wind10_ms", "shortwave_radiation": "ghi_wm2",
             "cloud_cover": "cloud_pct", "wind_gusts_10m": "gust10_ms"}     # gusts added 19 Dec 2026


LONG_NAMES = {"wind_speed_100m": "wind100_ms", "wind_gusts_10m": "gust10_ms", "direct_radiation": "dir_wm2",
              "diffuse_radiation": "dif_wm2", "direct_normal_irradiance": "dni_wm2"}


def om_prev():
    """Open-Meteo Previous Runs archive (free tier = RESEARCH ONLY, non-commercial) for models whose single-runs
    archive is short: per point and valid hour the value of the run ~1 day and ~2 days earlier (Open-Meteo
    previous_day1 / previous_day2: newest run with init <= valid - 24 h / - 48 h). ICON-CH2 from 29 Jul 2025.
    -> data/weather_fc/history_om_prev/<model>/<point>.csv.gz (valid_utc, <var>_d1, <var>_d2; GHI = mean of the
    hour ending at valid_utc). One call per point and ~2 months (counted as several calls by Open-Meteo)."""
    models = (_arg("--models") or "icon_ch2").split(",")
    start = pd.Timestamp(_arg("--start", "2025-07-29"))
    end = pd.Timestamp(NOW).tz_localize(None).floor("D") - pd.Timedelta(days=2)
    if _arg("--end"):                       # (21 Dec 2026) last valid day to fetch, e.g. a one-year pilot
        end = min(end, pd.Timestamp(_arg("--end")))
    # options (19 Dec 2026, D+7 multi-weather test); defaults keep the output above unchanged:
    #   --prev-vars v1,v2   Open-Meteo variables (default PREV_VARS); --prev-days 3,4,5,6,7 (default 1,2);
    #   --core-only         the 37 points of points.csv only; --long  write to history_om_prev/long/<model>/;
    #   a model not in RUNS is used as a raw Open-Meteo id (e.g. gfs_global, ecmwf_ifs025, gem_global).
    #   (20 Dec 2026, CH solar test) --points p1,p2  only these points (names from points.csv / extra_points.csv);
    #   --subdir NAME  write to history_om_prev/NAME/<model>/ (keeps other variable sets' files apart).
    #   (21 Dec 2026, DE wind cell pilot) --points-file points/<file>.csv  use only the points of that config file
    #   (columns point, lat, lon; path relative to this repo); --end YYYY-MM-DD  stop at that valid day;
    #   --sleep S  seconds between calls (default 0.5).
    pvars = {v: PREV_VARS.get(v, LONG_NAMES.get(v, v)) for v in _arg("--prev-vars").split(",")} \
        if _arg("--prev-vars") else PREV_VARS
    days = [int(x) for x in _arg("--prev-days", "1,2").split(",")]
    pts = _points(extra="--core-only" not in sys.argv)
    if _arg("--points-file"):
        pts = pd.read_csv(Path(__file__).resolve().parent.parent / _arg("--points-file"))[["point", "lat", "lon"]]
    if _arg("--points"):
        pts = pts[pts.point.isin(_arg("--points").split(","))]
    base = WX / "history_om_prev" / (_arg("--subdir") or ("long" if "--long" in sys.argv else ""))
    sess, calls, t0 = requests.Session(), 0, time.time()
    hourly = ",".join(f"{v}_previous_day{n}" for v in pvars for n in days)
    want = [f"{c}_d{n}" for c in pvars.values() for n in days]
    for m in models:
        om_id = RUNS[m][0] if m in RUNS else m
        outside = _empty(m) if m in RUNS else set()
        stored, new_out = 0, set()
        for p in pts.itertuples():
            if p.point in outside:
                continue
            codes = []
            f = base / m / f"{p.point}.csv.gz"
            old = pd.read_csv(f) if f.exists() else None
            s0 = start if old is None else max(start, pd.Timestamp(old.valid_utc.max()).floor("D"))
            if old is not None and any(c not in old for c in want):     # e.g. stored before gusts: refetch once
                s0 = start
            parts = []
            for a in pd.date_range(s0, end, freq="60D"):
                b = min(a + pd.Timedelta(days=59), end)
                for k in range(4):
                    try:
                        r = sess.get(OM_PREV, params=dict(latitude=p.lat, longitude=p.lon, hourly=hourly, models=om_id,
                                                          start_date=f"{a:%Y-%m-%d}", end_date=f"{b:%Y-%m-%d}",
                                                          timezone="GMT", wind_speed_unit="ms"), headers=UA, timeout=120)
                        calls += 1
                        if r.status_code == 429:
                            time.sleep(65 * (k + 1)); continue
                        break
                    except requests.RequestException:
                        time.sleep(10)
                codes.append(r.status_code)
                if r.status_code == 400 and len(codes) == 1 and "--long" not in sys.argv:   # outside the domain
                    break
                if not r.ok:
                    print(f"  {p.point}: status {r.status_code}", flush=True)
                    if "--long" in sys.argv and r.status_code != 400:   # keep the file gap-free: resume next run
                        break
                    continue
                h = pd.DataFrame(r.json().get("hourly", {}))
                if h.empty:
                    continue
                ren = {f"{v}_previous_day{n}": f"{c}_d{n}" for v, c in pvars.items() for n in days}
                h = h.rename(columns=ren).rename(columns={"time": "valid_utc"})
                parts.append(h)
                time.sleep(float(_arg("--sleep", "0.5")))      # --sleep (21 Dec 2026): stay under the hourly limit
            if codes == [400]:
                new_out.add(p.point)
            if not parts:
                continue
            d = pd.concat(parts)
            if d.drop(columns="valid_utc").notna().sum().sum() == 0:      # outside the model domain
                new_out.add(p.point)
                continue
            d["valid_utc"] = pd.to_datetime(d.valid_utc).dt.strftime("%Y-%m-%d %H:%M")
            if "--long" in sys.argv:                                   # hours before the model's archive starts
                d = d.dropna(how="all", subset=[c for c in want if c in d])
            if old is not None:
                d = pd.concat([old, d])
            d = d.drop_duplicates("valid_utc", keep="last").sort_values("valid_utc")
            f.parent.mkdir(parents=True, exist_ok=True)
            d.to_csv(f, index=False)
            stored += 1
        if new_out and m in RUNS:      # the single-runs archive answers these points with 400 too: om_history skips them from now on
            f = WX / "history_om_runs" / m / "_outside_domain.csv"
            f.parent.mkdir(parents=True, exist_ok=True)
            pd.DataFrame({"point": sorted(outside | new_out)}).to_csv(f, index=False)
            print(f"{m}: {len(new_out)} points outside the domain recorded", flush=True)
        print(f"{m}: previous-runs history stored for {stored} points ({calls} calls, {time.time() - t0:.0f} s)",
              flush=True)


# ------------------------------------------------------------------ AIFS from ECMWF open data (licence-clean)
AIFS_STEPS = range(18, 55, 6)
AIFS_PARAMS = ("2t", "100u", "100v", "ssrd", "tcc")


def aifs_history():
    import numpy as np
    from concurrent.futures import ThreadPoolExecutor
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import collect_ifs_open as IO
    IO._run_paths = lambda init, step: [f"{init:%Y%m%d}/{init:%H}z/aifs-single/0p25/oper/"
                                       f"{init:%Y%m%d%H}0000-{step}h-oper-fc"]
    IO.BASES = IO.MIRRORS[:1] + [IO.ECMWF]
    pts = _points()
    lat, lon = pts.lat.values, pts.lon.values
    out_dir = WX / "history_aifs"
    done = None
    for p in pts.point:
        f = out_dir / f"{p}.csv.gz"
        s = set(pd.read_csv(f, usecols=["init_utc"]).init_utc) if f.exists() else set()
        done = s if done is None else done & s
    start = pd.Timestamp(_arg("--start", "2025-03-01"))
    last = pd.Timestamp(NOW).tz_localize(None).floor("D")
    if NOW.hour < 7:                                       # today's 00Z run complete ~06:00 UTC
        last -= pd.Timedelta(days=1)
    inits = [i for i in pd.date_range(start, last, freq="D") if i.strftime("%Y-%m-%d %H:%M") not in done]
    inits = inits[: int(_arg("--max-runs", "400"))]
    print(f"aifs: {len(inits)} runs to fetch", flush=True)
    t0, rows, miss = time.time(), [], 0

    def one(job):
        init, step = job
        return job, IO.fetch_step(init.to_pydatetime(), step, AIFS_PARAMS, lat, lon)

    jobs = [(i, s) for i in inits for s in AIFS_STEPS]
    with ThreadPoolExecutor(8) as ex:
        res = dict(ex.map(one, jobs))
    for init in inits:
        got = [res[(init, s)] for s in AIFS_STEPS]
        if any(g is None for g in got):
            miss += 1
            continue
        for s, g in zip(AIFS_STEPS, got):
            for k, p in enumerate(pts.point):
                rows.append((p, init.strftime("%Y-%m-%d %H:%M"), s,
                             (init + pd.Timedelta(hours=s)).strftime("%Y-%m-%d %H:%M"),
                             round(float(g["2t"][k]) - 273.15, 2), round(float(np.hypot(g["100u"][k], g["100v"][k])), 2),
                             round(float(g["ssrd"][k]), 0), round(float(g["tcc"][k]), 3)))
    d = pd.DataFrame(rows, columns=["point", "init_utc", "lead_h", "valid_utc", "temp_c", "wind100_ms", "ssrd_jm2",
                                    "tcc"])
    out_dir.mkdir(parents=True, exist_ok=True)
    for p, g in d.groupby("point"):
        f = out_dir / f"{p}.csv.gz"
        g = g.drop(columns="point")
        if f.exists():
            g = pd.concat([pd.read_csv(f), g])
        g.drop_duplicates(["init_utc", "lead_h"]).sort_values(["init_utc", "lead_h"]).to_csv(f, index=False)
    print(f"aifs: {d.init_utc.nunique() if len(d) else 0} runs written, {miss} incomplete/missing "
          f"({time.time() - t0:.0f} s)")


# ------------------------------------------------------------------ ECMWF AIFS ensemble 00 UTC (CC BY 4.0)
def _aifs_ens_step(init, step, lat, lon):
    """{(member, param): values at the points} for control (member 0) + 50 perturbed members, or None."""
    import json
    import numpy as np
    import eccodes
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import collect_ifs_open as IO
    out = {}
    for typ in ("cf", "pf"):
        path = f"{init:%Y%m%d}/{init:%H}z/aifs-ens/0p25/enfo/{init:%Y%m%d%H}0000-{step}h-enfo-{typ}"
        ok = False
        for base in IO.MIRRORS[:1] + [IO.ECMWF]:
            r = IO._get(f"{base}/{path}.index")
            if r is None or r.status_code != 200:
                continue
            for rec in (json.loads(l) for l in r.text.splitlines() if l.strip()):
                if rec.get("param") not in AIFS_PARAMS or rec.get("levtype", "sfc") != "sfc":
                    continue
                m = int(rec.get("number", 0))
                a, n = rec["_offset"], rec["_length"]
                g = IO._get(f"{base}/{path}.grib2", headers={"Range": f"bytes={a}-{a + n - 1}"})
                if g is None or g.status_code not in (200, 206):
                    return None
                h = eccodes.codes_new_from_message(g.content)
                ni, nj = eccodes.codes_get(h, "Ni"), eccodes.codes_get(h, "Nj")
                la1 = eccodes.codes_get(h, "latitudeOfFirstGridPointInDegrees")
                lo1 = eccodes.codes_get(h, "longitudeOfFirstGridPointInDegrees")
                v = eccodes.codes_get_values(h).reshape(nj, ni)
                eccodes.codes_release(h)
                j = np.rint((la1 - lat) / 0.25).astype(int)
                i = np.rint((lon - lo1) / 0.25).astype(int) % ni
                out[(m, rec["param"])] = v[j, i]
            ok = True
            break
        if not ok:
            return None
    mem = {m for m, _ in out}
    if len(mem) < 51 or any((m, p) not in out for m in mem for p in AIFS_PARAMS):
        return None
    return out


def aifs_ens():
    """ECMWF AIFS ensemble (open data, CC BY 4.0, from mid-July 2025), 00 UTC run, control + 50 members, leads
    18..54 h every 6 h, nearest 0.25 deg cell at the 37 points -> data/weather_fc/history_aifs_ens/<yyyy-mm>.csv.gz
    (point, init_utc, lead_h, member (0 = control), temp_c, wind100_ms, ssrd_jm2 (accumulated from init), tcc).
    About 0.95 GB of range requests per run; --max-minutes bounds one job (the backfill takes several days of jobs)."""
    import numpy as np
    from concurrent.futures import ThreadPoolExecutor
    pts = pd.read_csv(WX / "points.csv")
    lat, lon = pts.lat.values, pts.lon.values
    out_dir = WX / "history_aifs_ens"
    done = set()
    for f in out_dir.glob("*.csv.gz"):
        done |= set(pd.read_csv(f, usecols=["init_utc"]).init_utc)
    start = pd.Timestamp(_arg("--start", "2025-07-01"))
    last = pd.Timestamp(NOW).tz_localize(None).floor("D")
    if NOW.hour < 7:                                       # today's 00Z ensemble complete ~06:40 UTC on the mirror
        last -= pd.Timedelta(days=1)
    inits = [i for i in pd.date_range(start, last, freq="D") if i.strftime("%Y-%m-%d %H:%M") not in done]
    newest_first = list(reversed(inits))                   # daily job: the new run first, then the backfill
    stop = time.time() + 60 * float(_arg("--max-minutes", "60"))
    print(f"aifs_ens: {len(inits)} runs to fetch", flush=True)
    t0, n_ok, miss, rows = time.time(), 0, 0, []
    with ThreadPoolExecutor(int(_arg("--workers", "7"))) as ex:
        for init in newest_first:
            if time.time() > stop:
                break
            got = list(ex.map(lambda s: _aifs_ens_step(init.to_pydatetime(), s, lat, lon), AIFS_STEPS))
            if any(g is None for g in got):
                miss += 1
                continue
            iu = init.strftime("%Y-%m-%d %H:%M")
            for s, g in zip(AIFS_STEPS, got):
                for m in sorted({k[0] for k in g}):
                    t, w = g[(m, "2t")] - 273.15, np.hypot(g[(m, "100u")], g[(m, "100v")])
                    for k, p in enumerate(pts.point):
                        rows.append((p, iu, s, m, round(float(t[k]), 2), round(float(w[k]), 2),
                                     round(float(g[(m, "ssrd")][k]), -2), round(float(g[(m, "tcc")][k]), 2)))
            n_ok += 1
    d = pd.DataFrame(rows, columns=["point", "init_utc", "lead_h", "member", "temp_c", "wind100_ms", "ssrd_jm2", "tcc"])
    out_dir.mkdir(parents=True, exist_ok=True)
    if len(d):
        d["ym"] = d.init_utc.str[:7]
        for ym, g in d.groupby("ym"):
            f = out_dir / f"{ym}.csv.gz"
            g = g.drop(columns="ym")
            if f.exists():
                g = pd.concat([pd.read_csv(f), g])
            g.drop_duplicates(["point", "init_utc", "lead_h", "member"]).sort_values(
                ["init_utc", "lead_h", "member", "point"]).to_csv(f, index=False)
    print(f"aifs_ens: {n_ok} runs written, {miss} incomplete/missing, {len(inits) - n_ok - miss} left "
          f"({time.time() - t0:.0f} s)")


# ------------------------------------------------------------------ ICON-CH2 from MeteoSwiss OGD (licence-clean)
CH2_COLL = "ch.meteoschweiz.ogd-forecasting-icon-ch2"
CH2_VARS = ["T_2M", "U_10M", "V_10M", "CLCT", "ASWDIR_S", "ASWDIFD_S"]


# ---- cells (added 22 Dec 2026): a ~10 % subset of the native grid -------------------------------------------------
# HIRES_CELLS=1 (default off: nothing changes): besides the points, each official run of a model listed in
# points/hires_cells.csv (a 0.06 deg lattice over the land of the countries in the domain plus further cells, stored
# as runs along latitude rows; coordinates only) is also
# stored at the nearest native grid point of every cell, for the 24 hours of D+1 local only, as one Parquet file per
# run: data/weather_fc/history_<model>_cells/<yyyy-mm>/<yyyymmddhh>.parquet (init_utc, lead_h, point, <variables>).
# Built from the same downloaded fields as the points: nothing is fetched twice.
HIRES_CELLS = os.environ.get("HIRES_CELLS", "0") == "1"
CELLS_FILE = Path(__file__).resolve().parent.parent / "points" / "hires_cells.csv"


def _cells(model):
    """Cells of a model; the file lists runs along latitude rows (row: model, area, lat, lon0, n, step -> lon0 + step k,
    step 0.06 deg unless given)."""
    if not HIRES_CELLS or not CELLS_FILE.exists():
        return None
    r = pd.read_csv(CELLS_FILE)
    r = r[r.model == model]
    if not len(r):
        return None
    lat = np.repeat(r.lat.values, r.n.values)
    st = r.step.fillna(0.06).values if "step" in r else np.full(len(r), 0.06)
    lon = np.concatenate([x + d * np.arange(n) for x, n, d in zip(r.lon0.values, r.n.values, st)]).round(3)
    area = np.repeat(r.area.values, r.n.values)
    pt = [f"h_{a.lower()}_{y:.2f}_{x:.2f}".replace("-", "m") for a, y, x in zip(area, lat, lon)]
    return pd.DataFrame({"point": pt, "area": area, "lat": lat, "lon": lon}).drop_duplicates("point").reset_index(drop=True)


def _cells_nearest(glat, glon, cells, max_km):
    """Nearest grid index per cell (any grid given as flat lat / lon arrays, degrees or radians); cells farther than
    max_km from every grid point are dropped. Returns (cells kept, grid index)."""
    from scipy.spatial import cKDTree
    glat, glon = np.asarray(glat, float), np.asarray(glon, float)
    if np.nanmax(np.abs(glat)) <= np.pi / 2 + 1e-6:
        glat, glon = np.degrees(glat), np.degrees(glon)

    def xyz(la, lo):
        la, lo = np.radians(la), np.radians(lo)
        return np.c_[np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)]
    d, i = cKDTree(xyz(glat, glon)).query(xyz(cells.lat.values, cells.lon.values))
    ok = d * 6371 < max_km
    return cells[ok].reset_index(drop=True), i[ok]


def _d1_leads(init, leads):
    """Leads whose valid hour falls on D+1 local (Europe/Zurich) of the run's day."""
    t = pd.Timestamp(init)
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    # next local midnight by calendar day (a local midnight + 24 h is not a midnight on clock-change days)
    d1 = (t.tz_convert(TZ).tz_localize(None).normalize() + pd.Timedelta(days=1)).tz_localize(TZ)
    return [n for n in leads if (t + pd.Timedelta(hours=n)).tz_convert(TZ).normalize() == d1]


def _write_cells(model, init, cells, cols):
    """cols: {name: array (lead, cell)} for the leads in cols['lead_h'] (1-D). One Parquet per run."""
    lead = np.asarray(cols.pop("lead_h"))
    nl, nc = len(lead), len(cells)
    t = pd.Timestamp(init)
    t = t.tz_convert("UTC").tz_localize(None) if t.tzinfo is not None else t
    init = t
    d = pd.DataFrame({"init_utc": t.strftime("%Y-%m-%d %H:%M"), "lead_h": np.repeat(lead, nc),
                      "point": np.tile(cells.point.values, nl)})
    for k, a in cols.items():
        d[k] = np.round(np.asarray(a, float).reshape(-1), 2).astype("float32")
    f = WX / f"history_{model}_cells" / f"{pd.Timestamp(init):%Y-%m}" / f"{pd.Timestamp(init):%Y%m%d%H}.parquet"
    f.parent.mkdir(parents=True, exist_ok=True)
    d.to_parquet(f, index=False, compression="zstd")
    print(f"{model} cells {pd.Timestamp(init):%Y-%m-%d %H}: {nc} cells x {nl} leads, {f.stat().st_size / 1e6:.1f} MB",
          flush=True)


def _hz_hours(h):
    d, rest = h[1:].split("DT")
    return int(d) * 24 + int(rest.split("H")[0])


ICON_CH = {   # MeteoSwiss OGD, control run; ch1 (12 Dec 2026): 1 km, runs every 3 h, leads 0-33 h, CH1+CH2 splice test
    "ch2": dict(coll=CH2_COLL, const="horizontal_constants_icon-ch2-eps.grib2", hours=(0, 6), every=6, max_lead=120,
                vars=CH2_VARS, opt=["VMAX_10M"], out="history_icon_ch2"),
    "ch1": dict(coll="ch.meteoschweiz.ogd-forecasting-icon-ch1", const="horizontal_constants_icon-ch1-eps.grib2",
                hours=(0, 3, 6), every=3, max_lead=33, vars=CH2_VARS, opt=["CLCL", "H_SNOW", "VMAX_10M"],
                out="history_icon_ch1"),
}
OPT_COLS = {"CLCL": "low_cloud_pct", "H_SNOW": "snow_depth_m", "VMAX_10M": "gust10_ms"}   # gust: 19 Dec 2026


def ch1_official():
    """ICON-CH1-EPS control run (CC BY 4.0), 00/03/06 UTC runs (the ones before the 09:00-10:55 cut-offs), leads 0-33 h,
    -> data/weather_fc/history_icon_ch1/<point>/<yyyy-mm>.csv.gz: the ICON-CH2 columns + low_cloud_pct, snow_depth_m."""
    return ch2_official("ch1")


def ch2_official(model: str = "ch2"):
    """MeteoSwiss ICON-CH2-EPS control run (CC BY 4.0, "Source: MeteoSwiss"), 00 and 06 UTC runs of the last 24 h
    (MeteoSwiss keeps each run 24 h), leads 0 to the end of D+1 local, nearest native-grid cell at the points inside
    the domain (< 10 km from a cell centre) -> data/weather_fc/history_icon_ch2/<point>/<yyyy-mm>.csv.gz
    (init_utc, lead_h, valid_utc, temp_c, wind10_ms, ghi_wm2 = mean of the hour ending at valid_utc, cloud_pct),
    same columns as history_icon_eu."""
    import numpy as np
    from concurrent.futures import ThreadPoolExecutor
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import collect_fresh_runs as F
    c = ICON_CH[model]
    COLL, VARS, OPT = c["coll"], c["vars"], c["opt"]
    out_dir = WX / c["out"]
    pts = pd.read_csv(WX / "points.csv")
    sess = requests.Session()
    coll = sess.get(f"https://data.geo.admin.ch/api/stac/v1/collections/{COLL}", headers=UA, timeout=60).json()
    href = coll["assets"][c["const"]]["href"]
    raw = sess.get(href, headers=UA, timeout=300).content
    import eccodes
    import tempfile
    lat = lon = None
    names = []
    with tempfile.NamedTemporaryFile(suffix=".grib2") as tf:
        tf.write(raw); tf.flush()
        with open(tf.name, "rb") as fh:
            while True:
                h = eccodes.codes_grib_new_from_file(fh)
                if h is None:
                    break
                try:
                    sn = eccodes.codes_get(h, "shortName")
                except Exception:
                    sn = "?"
                names.append(sn)
                if sn.lower() in ("tlat", "clat"):
                    lat = eccodes.codes_get_values(h)
                elif sn.lower() in ("tlon", "clon"):
                    lon = eccodes.codes_get_values(h)
                eccodes.codes_release(h)
    if lat is None or lon is None:
        print(f"icon_{model}: cell centres not found in the constants file (fields {sorted(set(names))[:20]})")
        return 1
    cells, _ = F._nearest_cells(lat, lon, pts)
    inside = F._nearest_cells.dist < 10
    print(f"icon_{model}: {int(inside.sum())} of {len(pts)} points inside the domain", flush=True)
    hc = _cells("icon_" + model)
    if hc is not None:
        hc, hidx = _cells_nearest(lat, lon, hc, 3)
        print(f"icon_{model}: {len(hc)} cells inside the domain", flush=True)
    rc, t0 = 0, time.time()
    last = pd.Timestamp(NOW).floor(f"{c['every']}h")
    for init in sorted(last - pd.Timedelta(hours=c["every"] * k) for k in range(24 // c["every"] + 1)):
        if init.hour not in c["hours"] or (NOW - init.to_pydatetime()) > timedelta(hours=23):
            continue
        key = init.strftime("%Y-%m-%d %H:%M")
        f0 = out_dir / pts.point[inside].iloc[0] / f"{init:%Y-%m}.csv.gz"
        fc = WX / f"history_icon_{model}_cells" / f"{init:%Y-%m}" / f"{init:%Y%m%d%H}.parquet"
        if f0.exists() and key in set(pd.read_csv(f0, usecols=["init_utc"]).init_utc) and (hc is None or fc.exists()):
            print(f"{key}: stored"); continue
        leads = range(0, min(_end_step(init), c["max_lead"]) + 1)
        urls, other = {}, {}
        for v in VARS + OPT:
            body = {"collections": [COLL], "forecast:reference_datetime": f"{init:%Y-%m-%dT%H}:00:00Z",
                    "forecast:variable": v, "forecast:perturbed": False, "limit": 100}
            url = "https://data.geo.admin.ch/api/stac/v1/search"
            for _ in range(5):
                r = sess.post(url, json=body, headers=UA, timeout=60)
                if not r.ok:
                    break
                j = r.json()
                for ft in j.get("features", []):
                    if ft.get("collection", COLL) != COLL:      # CH2 06 UTC searches also returned ICON-CH1 items
                        other[ft["collection"]] = other.get(ft["collection"], 0) + 1
                        continue
                    n = _hz_hours(ft["properties"]["forecast:horizon"])
                    if n in leads:
                        urls[(v, n)] = list(ft["assets"].values())[0]["href"]
                nxt = [ln for ln in j.get("links", []) if ln.get("rel") == "next"]
                if not nxt:
                    break
                url, body = nxt[0]["href"], nxt[0].get("body", body)
        if other:
            print(f"{key}: ignored items of other collections {other}", flush=True)
        need = [(v, n) for v in VARS for n in leads]
        miss = [k for k in need if k not in urls]
        # optional fields: all leads (lead 0 may be missing: gusts are a max over the past hour) or none
        opt = [v for v in OPT if all((v, n) in urls for n in leads if n > 0)]
        need += [(v, n) for v in opt for n in leads if (v, n) in urls]
        if miss:
            print(f"{key}: {len(miss)} of {len(need)} fields not published yet, skipped", flush=True); continue

        def get(k):
            for i in range(3):
                try:
                    r = sess.get(urls[k], headers=UA, timeout=120)
                    if r.ok:
                        return k, r.content
                except requests.RequestException:
                    pass
                time.sleep(5 * (i + 1))
            return k, None
        with ThreadPoolExecutor(12) as ex:
            got = dict(ex.map(get, need))
        if any(x is None for x in got.values()):
            print(f"{key}: download failed, skipped", flush=True); rc = 1; continue
        vals, hv = {}, {}
        try:
            for k, b in got.items():
                v, g = F._grib_values(b)
                if g["gridType"] != "unstructured_grid" or len(v) != len(lat):
                    raise ValueError(f"{k}: grid {g['gridType']} / {len(v)} values, item "
                                     f"{urls[k].split('?')[0].rsplit('/', 2)[-2]}")
                vals[k] = v[cells]
                if hc is not None:
                    hv[k] = v[hidx]
        except Exception as e:
            print(f"{key}: decode failed ({type(e).__name__}: {str(e)[:200]})", flush=True); rc = 1; continue
        rows = []
        for n in leads:
            ghi = None if n == 0 else np.clip(n * (vals[("ASWDIR_S", n)] + vals[("ASWDIFD_S", n)])
                                              - (n - 1) * (vals[("ASWDIR_S", n - 1)] + vals[("ASWDIFD_S", n - 1)]),
                                              0, None)
            for k, p in enumerate(pts.point):
                if not inside[k]:
                    continue
                rows.append((p, key, n, (init + pd.Timedelta(hours=n)).strftime("%Y-%m-%d %H:%M"),
                             vals[("T_2M", n)][k] - 273.15,
                             float(np.hypot(vals[("U_10M", n)][k], vals[("V_10M", n)][k])),
                             None if ghi is None else float(ghi[k]), vals[("CLCT", n)][k],
                             *[vals[(v, n)][k] if (v, n) in vals else None for v in OPT]))
        d = pd.DataFrame(rows, columns=["point", "init_utc", "lead_h", "valid_utc", "temp_c", "wind10_ms", "ghi_wm2",
                                        "cloud_pct"] + [OPT_COLS[v] for v in OPT])
        for p, g in d.groupby("point"):
            F._append(out_dir / p / f"{init:%Y-%m}.csv.gz", g.drop(columns="point").round(2), ["init_utc", "lead_h"])
        cl = [n for n in _d1_leads(init, leads) if n > 0]
        if hc is not None and cl:
            def acc(n):            # hourly mean of the hour ending at the lead (fields are means since the start)
                return n * (hv[("ASWDIR_S", n)] + hv[("ASWDIFD_S", n)])
            _write_cells("icon_" + model, init, hc, {
                "lead_h": cl,
                "temp_c": np.array([hv[("T_2M", n)] - 273.15 for n in cl]),
                "wind10_ms": np.array([np.hypot(hv[("U_10M", n)], hv[("V_10M", n)]) for n in cl]),
                "ghi_wm2": np.array([np.clip(acc(n) - acc(n - 1), 0, None) for n in cl]),
                "cloud_pct": np.array([hv[("CLCT", n)] for n in cl])})
        print(f"{model} {key}: {len(need)} files ({len(opt)} of {len(OPT)} optional fields), {d.point.nunique()} points written ({time.time() - t0:.0f} s)", flush=True)
    return rc


# ------------------------------------------------------------------ AROME from Meteo-France open data (licence-clean)
AROME_BASE = "https://meteofrance-pnt.s3.rbx.io.cloud.ovh.net/pnt"
MF_GUST = {"10fg", "fg10", "i10fg", "gust"}           # scalar 10 m gust short names (19 Dec 2026)
MF_GUST_UV = (("efg10", "nfg10"), ("10efg", "10nfg"), ("ugust", "vgust"))   # gust as u / v components
AROME_BLOCKS = [(0, 6), (7, 12), (13, 18), (19, 24), (25, 30), (31, 36), (37, 42), (43, 48), (49, 51)]


MF = {   # Meteo-France open data (Licence Ouverte 2.0 / Etalab, "Source: Meteo-France"); the bucket keeps ~14 days
    "arome": dict(path="arome/0025", name="arome__0025", pkgs=("SP1",), blocks=AROME_BLOCKS, digits=2, hour=3,
                  box=((37.5, 55.4), (-12, 16)), out="history_arome"),                  # AROME 0.025 grid EURW1S40
    # ARPEGE Europe 0.1 deg (EURAT01), added 18 Dec 2026 (PV multi-weather test): 00 UTC run; its time blocks are read
    # from the bucket listing (fallback: 12-hour blocks); ssrd from SP2 if SP1 lacks it.
    "arpege": dict(path="arpege/01", name="arpege__01", pkgs=("SP1", "SP2"), blocks=None, digits=3, hour=0,
                   box=((20.0, 72.0), (-32.0, 42.0)), out="history_arpege"),
}


def _mf_blocks(sess, cfg, iso):
    """(first, last) lead of each file of package SP1 for one run: from the bucket listing, else the fallback."""
    if cfg["blocks"]:
        return cfg["blocks"]
    pre = f"pnt/{iso}/{cfg['path']}/SP1/"
    try:
        r = sess.get(AROME_BASE.rsplit("/", 1)[0] + "/", params={"list-type": "2", "prefix": pre}, headers=UA, timeout=60)
        keys = re.findall(r"<Key>([^<]+)</Key>", r.text) if r.ok else []
    except requests.RequestException:
        keys = []
    out = sorted({(int(m.group(1)), int(m.group(2))) for k in keys
                  for m in [re.search(r"__(\d+)H(\d+)H__", k)] if m})
    return out or [(0, 12), (13, 24), (25, 36), (37, 48), (49, 60)]


def arome_official(model: str = "arome"):
    """Meteo-France AROME 0.025 deg (default) or ARPEGE Europe 0.1 deg (`mf_official arpege`), package SP1 (2t, 10u,
    10v, ssrd; ARPEGE: ssrd from SP2 if missing), the runs of the last --days days (the bucket keeps ~14 days), leads 0
    to the end of D+1 local, nearest grid point at the points inside the domain ->
    data/weather_fc/<history_arome|history_arpege>/<point>/<yyyy-mm>.csv.gz (init_utc, lead_h, valid_utc, temp_c,
    wind10_ms, ghi_wm2 = mean of the hour ending at valid_utc from the accumulated ssrd)."""
    import tempfile
    import eccodes
    import numpy as np
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import collect_fresh_runs as F
    cfg = MF[model]
    out_dir = WX / cfg["out"]
    pts = _points()
    (la0, la1), (lo0, lo1) = cfg["box"]
    inside = (pts.lat.between(la0, la1) & pts.lon.between(lo0, lo1)).values
    hc = _cells(model)
    if hc is not None:
        hc = hc[hc.lat.between(la0, la1) & hc.lon.between(lo0, lo1)].reset_index(drop=True)
        print(f"{model}: {len(hc)} cells inside the domain", flush=True)
    sess, rc, t0 = requests.Session(), 0, time.time()
    today = pd.Timestamp(NOW).floor("D")
    hr, dg = cfg["hour"], cfg["digits"]
    for init in [today - pd.Timedelta(days=k) + pd.Timedelta(hours=hr) for k in range(int(_arg("--days", "2")) - 1, -1, -1)]:
        if init > pd.Timestamp(NOW) - pd.Timedelta(hours=3):
            continue
        key = init.strftime("%Y-%m-%d %H:%M")
        f0 = out_dir / pts.point[inside].iloc[0] / f"{init:%Y-%m}.csv.gz"
        fc = WX / f"history_{model}_cells" / f"{init:%Y-%m}" / f"{init:%Y%m%d%H}.parquet"
        if f0.exists() and key in set(pd.read_csv(f0, usecols=["init_utc"]).init_utc) and (hc is None or fc.exists()):
            print(f"{model} {key}: stored"); continue
        end = _end_step(init)
        iso = f"{init:%Y-%m-%dT%H}:00:00Z"
        vals, hv = {}, {}
        seen = set()
        ok = True
        want = {"2t", "10u", "10v", "ssrd"} | MF_GUST | {c for uv in MF_GUST_UV for c in uv}
        for a, b in [x for x in _mf_blocks(sess, cfg, iso) if x[0] <= end]:
            for pkg in cfg["pkgs"]:
                if pkg != cfg["pkgs"][0] and any(("ssrd", n) in vals for n in range(max(a, 1), b + 1)):
                    break                                       # the first package already had ssrd
                u = (f"{AROME_BASE}/{iso}/{cfg['path']}/{pkg}/{cfg['name']}__{pkg}__"
                     f"{a:0{dg}d}H{b:0{dg}d}H__{iso}.grib2")
                r = None
                for k in range(3):
                    try:
                        r = sess.get(u, headers=UA, timeout=600)
                        if r.ok:
                            break
                    except requests.RequestException:
                        r = None
                    time.sleep(10 * (k + 1))
                if r is None or not r.ok:
                    if pkg == cfg["pkgs"][0]:
                        print(f"{model} {key}: block {a}-{b} h not served, run skipped", flush=True); ok = False
                    break
                with tempfile.NamedTemporaryFile(suffix=".grib2") as tf:
                    tf.write(r.content); tf.flush()
                    with open(tf.name, "rb") as fh:
                        while True:
                            h = eccodes.codes_grib_new_from_file(fh)
                            if h is None:
                                break
                            try:
                                sn = eccodes.codes_get(h, "shortName")
                                seen.add(sn)
                                if sn in want:
                                    step = eccodes.codes_get(h, "endStep")
                                    raw = eccodes.codes_get_message(h)
                                    v, g = F._grib_points(raw, pts[inside])
                                    if f"{g['dataDate']}{g['dataTime']:04d}" != init.strftime("%Y%m%d%H%M"):
                                        raise ValueError("run time in the file differs from the file name")
                                    vals[(sn, int(step))] = v
                                    if hc is not None:
                                        hv[(sn, int(step))] = F._grib_points(raw, hc)[0]
                            finally:
                                eccodes.codes_release(h)
            if not ok:
                break
        if not ok:
            continue
        leads = range(0, end + 1)
        miss = [(v, n) for v in ("2t", "10u", "10v") for n in leads if (v, n) not in vals]
        if miss:
            print(f"{model} {key}: {len(miss)} fields missing, run skipped", flush=True); rc = 1; continue
        if not any(k[0] == "ssrd" for k in vals):
            print(f"{model} {key}: no ssrd in the files (ghi left empty)", flush=True)

        def gust(n):                    # 10 m gust at lead n: scalar field, else the speed of its u / v components
            for sn in MF_GUST:
                if (sn, n) in vals:
                    return vals[(sn, n)]
            for cu, cv in MF_GUST_UV:
                if (cu, n) in vals and (cv, n) in vals:
                    return np.hypot(vals[(cu, n)], vals[(cv, n)])
            return None
        ng = sum(gust(n) is not None for n in range(0, end + 1))
        print(f"{model} {key}: gust at {ng} of {end + 1} leads; short names in the files {sorted(seen)}", flush=True)
        rows = []
        pin = pts.point[inside].tolist()
        for n in leads:
            ghi = None
            if n > 0 and ("ssrd", n) in vals:
                prev = vals.get(("ssrd", n - 1), np.zeros(len(pin)) if n == 1 else None)
                if prev is not None:
                    ghi = np.clip((vals[("ssrd", n)] - prev) / 3600.0, 0, None)
            gu = gust(n)
            for k, p in enumerate(pin):
                rows.append((p, key, n, (init + pd.Timedelta(hours=n)).strftime("%Y-%m-%d %H:%M"),
                             vals[("2t", n)][k] - 273.15, float(np.hypot(vals[("10u", n)][k], vals[("10v", n)][k])),
                             None if ghi is None else float(ghi[k]), None if gu is None else float(gu[k])))
        d = pd.DataFrame(rows, columns=["point", "init_utc", "lead_h", "valid_utc", "temp_c", "wind10_ms", "ghi_wm2",
                                        "gust10_ms"])
        for p, g in d.groupby("point"):
            F._append(out_dir / p / f"{init:%Y-%m}.csv.gz", g.drop(columns="point").round(2), ["init_utc", "lead_h"])
        cl = [n for n in _d1_leads(init, leads) if n > 0]
        if hc is not None and cl and all(("2t", n) in hv for n in cl):
            def rad(n):
                if ("ssrd", n) not in hv:
                    return np.full(len(hc), np.nan)
                prev = hv.get(("ssrd", n - 1), np.zeros(len(hc)) if n == 1 else None)
                return np.full(len(hc), np.nan) if prev is None else np.clip((hv[("ssrd", n)] - prev) / 3600.0, 0, None)
            _write_cells(model, init, hc, {
                "lead_h": cl,
                "temp_c": np.array([hv[("2t", n)] - 273.15 for n in cl]),
                "wind10_ms": np.array([np.hypot(hv[("10u", n)], hv[("10v", n)]) for n in cl]),
                "ghi_wm2": np.array([rad(n) for n in cl])})
        print(f"{model} {key}: {len(pin)} points, {len(leads)} leads written ({time.time() - t0:.0f} s)", flush=True)
    return rc


def mf_official():
    return arome_official(sys.argv[2] if len(sys.argv) > 2 and not sys.argv[2].startswith("--") else "arome")


I2I_BASE = "https://meteohub.agenziaitaliameteo.it/nwp/ICON-2I_SURFACE_PRESSURE_LEVELS"
I2I_VARS = ("T_2M", "U_10M", "V_10M", "ASWDIR_S", "ASWDIFD_S", "CLCT", "VMAX_10M")   # VMAX_10M (gust, optional,
                                                                                      # last): 19 Dec 2026


def i2i_official():
    """ItaliaMeteo-ARPAE ICON-2I (~2.2 km, Italy and surroundings) from MeteoHub open data (added 18 Dec 2026, PV
    multi-weather test; licence: see the MeteoHub "Attribuzioni e licenze" page, to confirm before any product use).
    00 UTC runs of the last --days days (MeteoHub keeps ~3 days, one GRIB file per variable and run), leads 0 to the
    end of D+1 local, nearest grid point within 5 km of each point (others = outside the domain) ->
    data/weather_fc/history_icon_2i/<point>/<yyyy-mm>.csv.gz (init_utc, lead_h, valid_utc, temp_c, wind10_ms,
    ghi_wm2 = direct + diffuse, mean of the hour ending at valid_utc from the means since the run start, cloud_pct)."""
    import tempfile
    import eccodes
    import numpy as np
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import collect_fresh_runs as F
    out_dir = WX / "history_icon_2i"
    pts = _points()
    hc0 = _cells("icon_2i")
    sess, rc, t0 = requests.Session(), 0, time.time()
    today = pd.Timestamp(NOW).floor("D")
    for init in [today - pd.Timedelta(days=k) for k in range(int(_arg("--days", "2")) - 1, -1, -1)]:
        key = init.strftime("%Y-%m-%d %H:%M")
        done = [f for f in out_dir.glob(f"*/{init:%Y-%m}.csv.gz")]
        fc = WX / "history_icon_2i_cells" / f"{init:%Y-%m}" / f"{init:%Y%m%d%H}.parquet"
        if done and key in set(pd.read_csv(done[0], usecols=["init_utc"]).init_utc) and (hc0 is None or fc.exists()):
            print(f"icon_2i {key}: stored"); continue
        end = _end_step(init)
        run = init.strftime("%Y%m%d%H")
        vals, near = {}, None
        hc, hidx, hv = None, None, {}
        for var in I2I_VARS:
            try:
                r = sess.get(f"{I2I_BASE}/{run}/{var}/", headers=UA, timeout=60)
                names = re.findall(r'href="([^"?/]+\.grib2?)"', r.text) if r.ok else []
            except requests.RequestException:
                names = []
            if not names:
                print(f"icon_2i {key}: {var} not served", flush=True); break
            try:
                r = sess.get(f"{I2I_BASE}/{run}/{var}/{names[0]}", headers=UA, timeout=900)
            except requests.RequestException:
                r = None
            if r is None or not r.ok:
                print(f"icon_2i {key}: {var} download failed", flush=True); break
            with tempfile.NamedTemporaryFile(suffix=".grib") as tf:
                tf.write(r.content); tf.flush()
                with open(tf.name, "rb") as fh:
                    while True:
                        h = eccodes.codes_grib_new_from_file(fh)
                        if h is None:
                            break
                        try:
                            eccodes.codes_set(h, "stepUnits", "h")   # ICON-2I files count steps in minutes ("0m")
                            step = int(eccodes.codes_get_long(h, "endStep"))
                            if step > end:
                                continue
                            if f"{eccodes.codes_get(h, 'dataDate')}{eccodes.codes_get(h, 'dataTime'):04d}" != init.strftime("%Y%m%d%H%M"):
                                raise ValueError("run time in the file differs from the folder name")
                            if near is None:          # nearest grid index per point, once per run (same grid for all)
                                near = []
                                for p in pts.itertuples():
                                    try:          # a point outside the ICON-2I domain raises an error
                                        n = eccodes.codes_grib_find_nearest(h, float(p.lat), float(p.lon))[0]
                                        near.append(n.index if n.distance <= 5.0 else -1)
                                    except eccodes.GribInternalError:
                                        near.append(-1)
                                near = np.array(near)
                            if hc0 is not None and hidx is None:   # cells: grid coordinates once per run
                                hc, hidx = _cells_nearest(eccodes.codes_get_array(h, "latitudes"),
                                                          eccodes.codes_get_array(h, "longitudes"), hc0, 3)
                            v = eccodes.codes_get_values(h)
                            vals[(var, step)] = np.where(near >= 0, v[np.clip(near, 0, None)], np.nan)
                            if hidx is not None:
                                hv[(var, step)] = v[hidx]
                        finally:
                            eccodes.codes_release(h)
        leads = range(0, end + 1)
        miss = [(v, n) for v in ("T_2M", "U_10M", "V_10M") for n in leads if (v, n) not in vals]
        if near is None and not vals and init == today and pd.Timestamp(NOW) < today + pd.Timedelta(hours=6):
            # the 00 UTC run is published around 03-05 UTC: an early start finds nothing yet (25 Dec 2026)
            print(f"icon_2i {key}: not published yet, next run fetches it", flush=True); continue
        if near is None or miss:
            print(f"icon_2i {key}: {len(miss)} fields missing, run skipped", flush=True); rc = 1; continue
        inside = near >= 0
        rows = []
        for n in leads:
            ghi = None
            if n > 0 and all((v, m) in vals for v in ("ASWDIR_S", "ASWDIFD_S") for m in (n, n - 1)):
                cur = vals[("ASWDIR_S", n)] + vals[("ASWDIFD_S", n)]
                prev = vals[("ASWDIR_S", n - 1)] + vals[("ASWDIFD_S", n - 1)]
                ghi = np.clip(n * cur - (n - 1) * prev, 0, None)      # means since the run start -> hourly mean
            for k, p in enumerate(pts.point):
                if not inside[k]:
                    continue
                cl, gu = vals.get(("CLCT", n)), vals.get(("VMAX_10M", n))
                rows.append((p, key, n, (init + pd.Timedelta(hours=n)).strftime("%Y-%m-%d %H:%M"),
                             vals[("T_2M", n)][k] - 273.15, float(np.hypot(vals[("U_10M", n)][k], vals[("V_10M", n)][k])),
                             None if ghi is None else float(ghi[k]), None if cl is None else float(cl[k]),
                             None if gu is None else float(gu[k])))
        d = pd.DataFrame(rows, columns=["point", "init_utc", "lead_h", "valid_utc", "temp_c", "wind10_ms", "ghi_wm2", "cloud_pct",
                                        "gust10_ms"])
        for p, g in d.groupby("point"):
            F._append(out_dir / p / f"{init:%Y-%m}.csv.gz", g.drop(columns="point").round(2), ["init_utc", "lead_h"])
        cl = [n for n in _d1_leads(init, leads) if n > 0]
        if hidx is not None and cl:
            def acc(n):
                if not all((v, n) in hv for v in ("ASWDIR_S", "ASWDIFD_S")):
                    return None
                return n * (hv[("ASWDIR_S", n)] + hv[("ASWDIFD_S", n)])
            ghi = [acc(n) - acc(n - 1) if acc(n) is not None and acc(n - 1) is not None else np.full(len(hc), np.nan)
                   for n in cl]
            cols = {"lead_h": cl, "temp_c": np.array([hv[("T_2M", n)] - 273.15 for n in cl]),
                    "wind10_ms": np.array([np.hypot(hv[("U_10M", n)], hv[("V_10M", n)]) for n in cl]),
                    "ghi_wm2": np.clip(np.array(ghi), 0, None)}
            if all(("CLCT", n) in hv for n in cl):
                cols["cloud_pct"] = np.array([hv[("CLCT", n)] for n in cl])
            print(f"icon_2i: {len(hc)} cells inside the domain", flush=True)
            _write_cells("icon_2i", init, hc, cols)
        print(f"icon_2i {key}: {int(inside.sum())} points inside, {len(leads)} leads written ({time.time() - t0:.0f} s)", flush=True)
    return rc


MEPS_BASE = "https://thredds.met.no/thredds"
MEPS_VARS = {"temp": ("air_temperature_2m",), "u": ("x_wind_10m",), "v": ("y_wind_10m",),
             "ghi": ("integral_of_surface_downwelling_shortwave_flux_in_air_wrt_time",),
             "dni": ("integral_of_surface_direct_normal_irradiance_wrt_time",),
             "cloud": ("cloud_area_fraction",),
             "gust": ("wind_speed_of_gust",)}          # gust (optional): 19 Dec 2026


def _meps_url(sess, init):
    """OPeNDAP path of the deterministic MEPS surface file of one run, from the day's thredds catalogue
    (meps_det_sfc_*.ncml from Oct 2023, meps_det_2_5km_*.nc before). None if the run is not archived."""
    day = init.strftime("%Y/%m/%d")
    try:
        r = sess.get(f"{MEPS_BASE}/catalog/meps25epsarchive/{day}/catalog.xml", headers=UA, timeout=60)
    except requests.RequestException:
        return None
    paths = re.findall(r'urlPath="([^"]+)"', r.text) if r.ok else []
    tag = init.strftime("%Y%m%dT%HZ")
    for pref in ("meps_det_sfc_", "meps_det_2_5km_", "meps_det_vdiv_2_5km_", "meps_subset_2_5km_", "meps_extracted_2_5km_"):
        hit = [q for q in paths if q.rsplit("/", 1)[-1].startswith(pref) and tag in q]
        if hit:
            return f"{MEPS_BASE}/dodsC/{hit[0]}"
    return None


_MEPS_NC = {}


def _meps_read(args):
    """One variable at one grid cell of one MEPS run (worker process; keeps one netCDF handle per run URL)."""
    import numpy as np
    from netCDF4 import Dataset
    url, var, yx, t1 = args
    for attempt in range(3):            # thredds drops a DAP read now and then: reopen and retry twice
        try:
            if url not in _MEPS_NC:
                for h in _MEPS_NC.values():
                    h.close()
                _MEPS_NC.clear()
                _MEPS_NC[url] = Dataset(url)
            v = _MEPS_NC[url].variables[var]
            sl = [slice(0, t1) if d == "time" else yx[0] if d == "y" else yx[1] if d == "x" else 0 for d in v.dimensions]
            return np.ma.filled(np.asarray(v[tuple(sl)], dtype=float).ravel(), np.nan)
        except (OSError, RuntimeError):
            h = _MEPS_NC.pop(url, None)
            if h is not None:
                try:
                    h.close()
                except Exception:
                    pass
            if attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))


def meps_official():
    """MET Norway MEPS 2.5 km control run (MetCoOp: Norway, Sweden, Finland, Denmark, Baltics, northern Germany/Poland;
    licence CC BY 4.0 / NLOD, "Data from MET Norway") from the thredds archive, which keeps the deterministic surface
    files since 2016 (added 18 Dec 2026, PV multi-weather test). Runs --hours (default 00) from --start (default
    today − --days) to today, at most --max-runs per call, oldest first; OPeNDAP point reads only (one request per
    variable and point), --workers parallel. Nearest grid point within 3 km (others = outside the domain) ->
    data/weather_fc/history_meps/<point>/<yyyy-mm>.csv.gz (init_utc, lead_h, valid_utc, temp_c, wind10_ms,
    ghi_wm2 / dni_wm2 = mean of the hour ending at valid_utc from the accumulations, cloud_pct)."""
    import multiprocessing as mp
    from concurrent.futures import ProcessPoolExecutor
    from concurrent.futures.process import BrokenProcessPool
    import numpy as np
    from netCDF4 import Dataset, num2date
    import collect_fresh_runs as F
    days = int(_arg("--days", "2"))
    hours = [int(h) for h in (_arg("--hours") or "0").split(",")]
    today = pd.Timestamp.now("UTC").floor("D").tz_localize(None)
    start = pd.Timestamp(_arg("--start")) if _arg("--start") else today - pd.Timedelta(days=days)
    max_runs, workers = int(_arg("--max-runs", "400")), int(_arg("--workers", "4"))
    max_min = float(_arg("--max-minutes", "150"))
    pts = _points()
    out_dir = WX / "history_meps"
    out_dir.mkdir(parents=True, exist_ok=True)
    sess = requests.Session()
    inits = [d + pd.Timedelta(hours=h) for d in pd.date_range(start, today) for h in hours]
    stored = {}
    for f in out_dir.glob("*/*.csv.gz"):
        stored.setdefault(f.name, set()).update(pd.read_csv(f, usecols=["init_utc"]).init_utc)
    todo = [i for i in inits if i.strftime("%Y-%m-%d %H:%M") not in stored.get(f"{i:%Y-%m}.csv.gz", set())
            and i + pd.Timedelta(hours=4) < pd.Timestamp.now("UTC").tz_localize(None)]
    print(f"meps: {len(todo)} runs to fetch from {start:%Y-%m-%d} (max {max_runs})", flush=True)
    grids, rc, t0, n_ok, fails = {}, 0, time.time(), 0, 0
    for init in todo[:max_runs]:
        if time.time() - t0 > max_min * 60:
            print(f"meps: --max-minutes {max_min:.0f} reached", flush=True); break
        key = init.strftime("%Y-%m-%d %H:%M")
        url = _meps_url(sess, init)
        if url is None:
            print(f"meps {key}: not archived", flush=True); continue
        try:
            try:
                nc = Dataset(url)
            except OSError:
                time.sleep(5)               # one retry: thredds answers a DAP error now and then
                nc = Dataset(url)
        except OSError as e:
            print(f"meps {key}: open failed ({str(e)[:60]})", flush=True); rc = 1
            fails += 1
            if "Access denied" in str(e) or "HTTP 403" in str(e) or fails >= 8:
                print("meps: stopping (refused or 8 open failures in a row)", flush=True)
                break                       # do not hammer the server
            continue
        fails = 0
        try:
            names = {k: next((c for c in cands if c in nc.variables), None) for k, cands in MEPS_VARS.items()}
            if not all(names[k] for k in ("temp", "u", "v")):
                print(f"meps {key}: variables missing {[k for k, v in names.items() if not v]}", flush=True); rc = 1; continue
            lat, lon = nc.variables["latitude"], nc.variables["longitude"]
            gk = lat.shape
            if gk not in grids:          # nearest grid cell per point, once per grid shape
                la, lo = np.asarray(lat[:]), np.asarray(lon[:])
                idx = []
                for p in pts.itertuples():
                    d2 = ((la - p.lat) * 111.2) ** 2 + ((lo - p.lon) * 111.2 * np.cos(np.radians(p.lat))) ** 2
                    j = int(np.argmin(d2))
                    idx.append(np.unravel_index(j, la.shape) if d2.flat[j] <= 9.0 else None)
                grids[gk] = idx
                print(f"meps: grid {gk}, {sum(i is not None for i in idx)} of {len(idx)} points inside", flush=True)
            idx = grids[gk]
            tv = nc.variables["time"]
            valid = pd.to_datetime([str(t) for t in num2date(tv[:], tv.units, only_use_cftime_datetimes=False)])
            leads = np.round((valid - init) / pd.Timedelta(hours=1)).astype(int)
            end = _end_step(init.tz_localize("UTC"))
            keep = np.where((leads >= 0) & (leads <= end))[0]
            if len(keep) == 0 or leads[0] != 0:
                print(f"meps {key}: unexpected time axis", flush=True); rc = 1; continue
            t1 = int(keep[-1]) + 1

            # libnetcdf is not thread-safe even with one handle per thread (20 Dec 2026: segfault in a backfill
            # batch), so the point reads run in worker processes, each with its own handle per run
            jobs = [(p, yx, k, names[k]) for p, yx in zip(pts.point, idx) if yx is not None
                    for k in names if names[k]]
            with ProcessPoolExecutor(workers, mp_context=mp.get_context("spawn")) as ex:
                vals = list(ex.map(_meps_read, [(url, j[3], j[1], t1) for j in jobs]))
            res = dict(zip([(p, k) for p, _, k, _ in jobs], vals))
        except (OSError, RuntimeError, KeyError, BrokenProcessPool) as e:
            print(f"meps {key}: read failed ({type(e).__name__}: {str(e)[:80]})", flush=True); rc = 1; continue
        finally:
            nc.close()
        rows = []
        for p in sorted({p for p, _ in res}):
            g = {k: res.get((p, k)) for k in names}
            def hourly(a):
                if a is None:
                    return [None] * t1
                h = np.diff(a, prepend=np.nan) / 3600.0
                h[0] = np.nan
                return np.clip(h, 0, None)
            ghi, dni = hourly(g["ghi"]), hourly(g["dni"])
            for n in range(t1):
                cl = g["cloud"]
                gu = g["gust"]
                rows.append((p, key, int(leads[n]), valid[n].strftime("%Y-%m-%d %H:%M"), g["temp"][n] - 273.15,
                             float(np.hypot(g["u"][n], g["v"][n])), ghi[n], dni[n],
                             None if cl is None else float(cl[n]) * (100.0 if np.nanmax(cl) <= 1.0 else 1.0),
                             None if gu is None else float(gu[n])))
        d = pd.DataFrame(rows, columns=["point", "init_utc", "lead_h", "valid_utc", "temp_c", "wind10_ms", "ghi_wm2",
                                        "dni_wm2", "cloud_pct", "gust10_ms"])
        for p, g in d.groupby("point"):
            F._append(out_dir / p / f"{init:%Y-%m}.csv.gz", g.drop(columns="point").round(2), ["init_utc", "lead_h"])
        n_ok += 1
        if n_ok <= 3 or n_ok % 25 == 0:
            print(f"meps {key}: {d.point.nunique()} points, {t1} leads written ({time.time() - t0:.0f} s, {n_ok} runs)", flush=True)
    print(f"meps: {n_ok} runs written ({time.time() - t0:.0f} s)", flush=True)
    # a run that failed is not stored and is retried by the next call; fail the job only when nothing could be read
    return rc if n_ok == 0 and todo else 0


AEMET_BASE = "https://opendata.aemet.es/opendata/api"


def _aemet_json(sess, path):
    """AEMET OpenData two-step call: the API answers with a 'datos' URL that holds the JSON (ISO-8859-15)."""
    key = os.environ.get("AEMET_API_KEY", "")
    h = {"api_key": key, "User-Agent": UA["User-Agent"]}
    for i in range(3):
        try:
            r = sess.get(AEMET_BASE + path, headers=h, timeout=60)
            js = r.json() if r.ok else {}
            if js.get("datos"):
                d = sess.get(js["datos"], headers=h, timeout=60)
                if d.ok:
                    return json.loads(d.content.decode("iso-8859-15"))
        except (requests.RequestException, ValueError):
            pass
        time.sleep(5 * (i + 1))           # AEMET limits requests per minute
    return None


def aemet_towns():
    """AEMET hourly forecasts per town (municipio/horaria; AEMET OpenData, reuse with attribution "Fuente: AEMET")
    for the town nearest each Spanish point (added 19 Dec 2026, PV multi-weather test). AEMET publishes no model grids
    and keeps no archive, so every call stores the forecast of that moment with its issue time (elaborado, Madrid
    time -> UTC). Needs secret AEMET_API_KEY. -> data/weather_fc/history_aemet/<point>/<yyyy-mm>.csv.gz
    (issued_utc, valid_utc, temp_c, wind10_ms, sky_code, precip_mm)."""
    if not os.environ.get("AEMET_API_KEY"):
        print("aemet: no AEMET_API_KEY, skipped"); return 0
    sess = requests.Session()
    pts = _points()
    pts = pts[pts.area == "ES"]
    towns = _aemet_json(sess, "/maestro/municipios")
    if not towns:
        # side source (research input): a dead AEMET no longer turns the whole weather run red (user card 1 Jan 2027);
        # the series-age / data-quality checks watch the age of history_aemet instead
        print("::warning::aemet: town list not served (side source, run stays green)"); return 0
    tw = pd.DataFrame(towns)
    lat_c = next(c for c in tw.columns if c.startswith("latitud_dec"))
    lon_c = next(c for c in tw.columns if c.startswith("longitud_dec"))
    tw["la"], tw["lo"] = pd.to_numeric(tw[lat_c], errors="coerce"), pd.to_numeric(tw[lon_c], errors="coerce")
    tw = tw.dropna(subset=["la", "lo"])
    out_dir = WX / "history_aemet"
    rc, n = 0, 0
    for p in pts.itertuples():
        d2 = (tw.la - p.lat) ** 2 + ((tw.lo - p.lon) * np.cos(np.radians(p.lat))) ** 2
        code = str(tw.loc[d2.idxmin(), "id"]).replace("id", "")
        js = _aemet_json(sess, f"/prediccion/especifica/municipio/horaria/{code}")
        if not js:
            print(f"::warning::aemet {p.point}: no forecast"); continue
        x = js[0]
        issued = pd.Timestamp(x["elaborado"]).tz_localize("Europe/Madrid").tz_convert("UTC").tz_localize(None)
        rows = {}
        for dia in x["prediccion"]["dia"]:
            day = pd.Timestamp(dia["fecha"][:10])

            def put(field, vals, conv):
                for v in vals or []:
                    if str(v.get("periodo", "")).isdigit() and (v.get("value") not in (None, "") or v.get("velocidad")):
                        t = (day + pd.Timedelta(hours=int(v["periodo"]))).tz_localize("Europe/Madrid", ambiguous="NaT",
                                                                                     nonexistent="NaT")
                        if t is not pd.NaT:
                            rows.setdefault(t.tz_convert("UTC").tz_localize(None), {})[field] = conv(v)
            put("temp_c", dia.get("temperatura"), lambda v: float(v["value"]))
            put("sky_code", dia.get("estadoCielo"), lambda v: str(v["value"]))
            put("precip_mm", dia.get("precipitacion"), lambda v: 0.0 if v["value"] == "Ip" else float(v["value"]))
            put("wind10_ms", [w for w in dia.get("vientoAndRachaMax", []) if w.get("velocidad")],
                lambda v: float(v["velocidad"][0]) / 3.6)
            put("gust10_ms", [w for w in dia.get("vientoAndRachaMax", []) if not w.get("velocidad")],   # racha max
                lambda v: float(v["value"]) / 3.6)
        if not rows:
            print(f"::warning::aemet {p.point}: empty forecast"); continue
        d = pd.DataFrame.from_dict(rows, orient="index").sort_index()
        d.insert(0, "valid_utc", d.index.strftime("%Y-%m-%d %H:%M"))
        d.insert(0, "issued_utc", issued.strftime("%Y-%m-%d %H:%M"))
        for c in ("temp_c", "wind10_ms", "sky_code", "precip_mm", "gust10_ms"):
            if c not in d:
                d[c] = None
        import collect_fresh_runs as F
        F._append(out_dir / p.point / f"{issued:%Y-%m}.csv.gz",
                  d[["issued_utc", "valid_utc", "temp_c", "wind10_ms", "sky_code", "precip_mm", "gust10_ms"]].round(2),
                  ["issued_utc", "valid_utc"])
        n += 1
        time.sleep(2)
    print(f"aemet: {n} of {len(pts)} points stored", flush=True)
    return rc


if __name__ == "__main__":
    r = {"arome_official": arome_official, "arrival": arrival, "om_history": om_history, "aifs_history": aifs_history, "aifs_ens": aifs_ens, "om_prev": om_prev,
         "ch2_official": ch2_official, "ch1_official": ch1_official, "mf_official": mf_official, "i2i_official": i2i_official, "meps_official": meps_official, "aemet_towns": aemet_towns}[sys.argv[1]]()
    sys.exit(r or 0)
