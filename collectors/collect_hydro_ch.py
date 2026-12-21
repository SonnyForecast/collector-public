#!/usr/bin/env python3
"""Swiss inflow and snow inputs for the hydro block (reservoir water value, PyPSA, multi-zone, HPFC).
Added 5 Dec 2026 (thread "Collect Swiss inflow and snowmelt data"). All sources free, no key:

  foen   FOEN/BAFU hydrological observations, GraphQL https://data.bafu.admin.ch/api ("Open use. Must provide the
         source", commercial use allowed). Daily mean discharge Q (m3/s) at every active station that measures Q.
           data/hydro_ch/foen_stations.csv          no, name, river, lat, lon, coverage, status
           data/hydro_ch/foen_q_daily.csv           date (local day, Europe/Zurich), one column per station number
           data/hydro_ch/foen_q_first_seen.csv      date, station, first_seen_utc, value, release   (no look-ahead:
                                                    the first value we saw and when; provisional data get revised)
  foen_wt  (opt-in part, 21 Dec 2026, thread "Collect river and Rhine data for plant limits") FOEN daily mean WATER
         TEMPERATURE WT (°C) at every station that measures it (Aare at Brugg / Stilli / Felsenau around Beznau, Rhine,
         Rhône at Chancy / Geneva upstream of Bugey, Doubs, ...). Inputs for nuclear river-cooling limits.
           data/hydro_ch/foen_wt_daily.csv          date (local day), one column per station number
           data/hydro_ch/foen_wt_first_seen.csv     date, station, first_seen_utc, value, release (live runs only)
         Not in the default parts: run with --parts foen_wt (plant_limits.yml); --history --start 2015-01-01 backfills.
  fcst   FOEN hydrological forecasts as shown on hydrodaten.admin.ch (plot JSON per station; "Die hydrologischen
         Vorhersagen dürfen frei verwendet werden", AGB 16.09.2019). Ensemble median / p25 / p75 / min / max of Q,
         aggregated to local days. Archive starts with this collector (no forecast history is published).
           data/hydro_ch/foen_q_forecast_archive.csv  issue_utc, station, date, q_median, q_p25, q_p75, q_min, q_max, n
  snow   MeteoSwiss open data (OGD, "Source: MeteoSwiss"): daily snow depth at 06 UTC (cm), new snow 06-06 UTC (cm),
         precipitation 06-06 UTC following day (mm), 2 m mean temperature (°C) for stations >= 1000 m in the Alps.
         Wide files, one column per station (abbreviation), date = MeteoSwiss reference day (UTC).
           data/hydro_ch/meteoswiss_<param>_daily.csv  for hs (snow depth), hn (new snow), rr (precip), ta (temp)
           data/hydro_ch/meteoswiss_stations.csv
  slf    SLF measurement API (CC BY 4.0, source: SLF): IMIS daily snow height HS and modelled 1-day new snow HN_1D
         (cm); study plots HS, HN_1D, new-snow water equivalent HNW_1D (mm). The API serves only recent days, so the
         archive starts now (history: measurement-data.slf.ch file download, not collected yet).
           data/hydro_ch/slf_imis_daily_snow.csv, data/hydro_ch/slf_study_plot_daily.csv
  era5   Copernicus reanalysis (CC BY 4.0) via the Open-Meteo archive API (free tier, non-commercial; same terms as
         the rivers collector) at reservoir catchment points, daily (UTC days): ERA5-Land mean snow depth (m) and 2 m
         mean temperature (°C); ERA5 snowfall (cm) and precipitation (mm) — Open-Meteo serves no ERA5-Land SWE,
         snowfall or precipitation. ERA5T latency ~5 days. Plus the Open-Meteo 10-day forecast (best-match models:
         SWE mm at 00 UTC, mean snow depth m, snowfall, precipitation, temperature) archived with its issue time.
           data/hydro_ch/era5land_{snowdepth,t2m}_daily.csv, era5_{snowfall,precip}_daily.csv  one column per point
           data/hydro_ch/snow_forecast_archive.csv     issue_utc, point, date, snowfall_cm, precip_mm, t2m_c, swe_mm,
                                                       snowdepth_m
           data/hydro_ch/points.csv                    point, region, lat, lon (reservoir catchments)

Each run appends to data/hydro_ch/availability.csv: run_utc, part, last date with data (publication-time record).
Logs print counts and date ranges only.

    python collect_hydro_ch.py                       # daily: all parts, recent days
    python collect_hydro_ch.py --history             # from --start (default 2010-01-01)
    python collect_hydro_ch.py --parts foen snow
"""
import argparse
import io
import json
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "hydro_ch"
S = requests.Session()
S.headers["User-Agent"] = "collector-public (github.com/SonnyForecast/collector-public)"
NOW = datetime.now(timezone.utc).replace(microsecond=0)
NOW_S = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")

# Reservoir / pumped-storage catchments (approximate dam or catchment centre). Region = main hydro region.
POINTS = {
    "grande_dixence": ("valais", 46.08, 7.40), "mauvoisin": ("valais", 45.98, 7.35),
    "emosson": ("valais", 46.07, 6.93), "mattmark": ("valais", 46.05, 7.96), "moiry": ("valais", 46.15, 7.57),
    "aletsch_massa": ("valais", 46.45, 8.05), "nant_de_drance": ("valais", 46.10, 6.94),
    "grimsel": ("bernese_oberland", 46.57, 8.33), "oberaar": ("bernese_oberland", 46.55, 8.25),
    "gelmer": ("bernese_oberland", 46.61, 8.33), "gasteren_kander": ("bernese_oberland", 46.47, 7.70),
    "sanetsch": ("bernese_oberland", 46.33, 7.29),
    "zervreila": ("grisons", 46.58, 9.10), "lago_di_lei": ("grisons", 46.47, 9.45),
    "albigna": ("grisons", 46.33, 9.65), "bernina_lago_bianco": ("grisons", 46.41, 10.02),
    "sufers_rheinwald": ("grisons", 46.53, 9.30), "livigno_punt_dal_gall": ("grisons", 46.62, 10.18),
    "curnera_nalps": ("grisons", 46.62, 8.70),
    "ritom": ("ticino", 46.53, 8.69), "sambuco": ("ticino", 46.48, 8.65), "luzzone": ("ticino", 46.56, 8.96),
    "verzasca": ("ticino", 46.25, 8.85), "naret": ("ticino", 46.46, 8.58),
    "limmern_muttsee": ("central", 46.84, 8.99), "goescheneralp": ("central", 46.65, 8.50),
    "kloental": ("central", 47.03, 8.98),
}
ALPINE_CANTONS = {"VS", "BE", "GR", "TI", "UR", "GL", "OW", "NW", "SZ", "SG", "VD", "FR", "LU", "AI", "AR"}


def get(url, tries=5, **kw):
    last = ""
    for i in range(tries):
        try:
            r = S.get(url, timeout=120, **kw)
            if r.status_code == 200:
                return r
            last = str(r.status_code)
            if r.status_code in (400, 404):
                break
        except requests.RequestException as e:
            last = type(e).__name__
        time.sleep(60 * (i + 1) if last == "429" else 10 * (i + 1))
    raise RuntimeError(f"gave up ({last})")


def merge_wide(path, new, index_name="date"):
    """Update a wide file: new values overwrite old ones for the same date/column; keep all old rows."""
    new = new.copy()
    new.index = pd.to_datetime(new.index).strftime("%Y-%m-%d")
    new.index.name = index_name
    if path.exists():
        old = pd.read_csv(path, index_col=0, dtype={0: str})
        old.columns = old.columns.astype(str)
        new = new.combine_first(old) if len(new) else old   # new values win, old rows kept
    new = new.groupby(level=0).last().sort_index()   # one row per date
    new = new[sorted(new.columns, key=str)]
    new.to_csv(path, float_format="%.4g")
    return new


def append_rows(path, df, key):
    if path.exists():
        old = pd.read_csv(path, dtype=str)
        df = pd.concat([old, df.astype(str)]).drop_duplicates(key, keep="first")
    df.to_csv(path, index=False)
    return df


def availability(part, last):
    f = OUT / "availability.csv"
    row = pd.DataFrame([{"run_utc": NOW_S, "part": part, "last_date": last}])
    row.to_csv(f, mode="a", header=not f.exists(), index=False)
    print(f"  {part}: last date with data {last}")


# ---------------------------------------------------------------- FOEN observations
API = "https://data.bafu.admin.ch/api"


def gql(q, v=None):
    for i in range(5):
        try:
            r = S.post(API, json={"query": q, "variables": v or {}}, timeout=180)
            j = r.json()
            if "errors" in j:
                raise RuntimeError(j["errors"][0].get("message", "")[:160])
            return j["data"]
        except (requests.RequestException, ValueError) as e:
            err = type(e).__name__
        time.sleep(10 * (i + 1))
    raise RuntimeError(f"FOEN API gave up ({err})")


def foen_stations():
    d = gql('{ water { observations { stations(limit: 5000) { no name riverName latitude longitude status '
            'coverageFrom coverageTo } } } }')
    st = pd.DataFrame(d["water"]["observations"]["stations"])
    st.to_csv(OUT / "foen_stations.csv", index=False)
    return st


Q_DAILY = ('query($a:AWSDateTime!,$b:AWSDateTime!%s){ water { observations { data_1day_mean(where:{%s '
           'parameterName:{_eq:"Q"}, timestamp:{_gte:$a,_lt:$b}}) { timestamp value releaseState station { no } } } } }')


def _q_rows(d):
    x = pd.DataFrame(d["water"]["observations"]["data_1day_mean"])
    if x.empty:
        return x
    x["station"] = x.pop("station").map(lambda s: s["no"])
    # daily means are stamped at local midnight in UTC (23:00Z / 22:00Z): convert to the local day
    x["date"] = pd.to_datetime(x["timestamp"], utc=True).dt.tz_convert("Europe/Zurich").dt.strftime("%Y-%m-%d")
    return x


def _q_window(t0, t1):
    """All stations' daily Q between t0 and t1. Since 6 Dec 2026 the 21-day window for all stations exceeds the API's
    10 000-row cap: query 7-day pieces and halve a piece again whenever it still hits the cap."""
    out, t = [], t0
    while t < t1:
        u = min(t + pd.Timedelta(days=7), t1)
        out += _q_piece(t, u)
        t = u
    return out


def _q_piece(t0, t1):
    try:
        return [_q_rows(gql(Q_DAILY % ("", ""), {"a": t0.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                                   "b": t1.strftime("%Y-%m-%dT%H:%M:%SZ")}))]
    except RuntimeError as e:
        if "10000 rows" not in str(e) or t1 - t0 <= pd.Timedelta(days=1):
            raise
    mid = t0 + (t1 - t0) / 2
    return _q_piece(t0, mid) + _q_piece(mid, t1)


def foen(history, start):
    st = foen_stations()
    active = st[st.status == "Aufgebaut"].no.tolist()
    print(f"  FOEN stations {len(st)}, active {len(active)}")
    rows = []
    if history:
        a = f"{start}T00:00:00Z"
        b = (NOW + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00Z")
        t0, t1 = pd.Timestamp(a), pd.Timestamp(b)
        q1, mid, q3 = [(t0 + (t1 - t0) * f).strftime("%Y-%m-%dT00:00:00Z") for f in (0.25, 0.5, 0.75)]
        for k, no in enumerate(active):   # one station per query: < 10 000 rows each from 2000 on
            if k % 25 == 0:
                print(f"  FOEN history: station {k}/{len(active)}", flush=True)
            x = None
            for win in ([(a, b)], [(a, mid), (mid, b)], [(a, q1), (q1, mid), (mid, q3), (q3, b)]):
                try:   # stations with several Q series exceed the 10 000-row cap: split the period
                    x = pd.concat([_q_rows(gql(Q_DAILY % (",$s:String!", "station:{no:{_eq:$s}},"),
                                               {"a": u, "b": v, "s": no})) for u, v in win])
                    break
                except RuntimeError as e:
                    err = str(e)[:60]
            if x is None:
                print("  FAILED station", no, err); continue
            if len(x):
                rows.append(x)
            time.sleep(0.3)
    else:
        a = (NOW - timedelta(days=21)).strftime("%Y-%m-%dT00:00:00Z")
        b = (NOW + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00Z")
        rows += _q_window(pd.Timestamp(a), pd.Timestamp(b))
    x = pd.concat(rows) if rows else pd.DataFrame()
    if x.empty:
        print("  FOEN: no rows"); return
    x["value"] = pd.to_numeric(x["value"], errors="coerce")
    dup = x.groupby(["date", "station"]).size()
    if (dup > 1).any():   # a few stations serve two Q series (e.g. two channels): keep their daily maximum, report
        multi = dup[dup > 1].reset_index().station.unique()
        print(f"  FOEN stations with >1 Q value per day: {len(multi)} {sorted(multi)[:10]}")
    w = x.pivot_table(index="date", columns="station", values="value", aggfunc="max")
    w = merge_wide(OUT / "foen_q_daily.csv", w)
    print(f"  FOEN Q daily: {x.station.nunique()} stations, {x.date.nunique()} days, {x.date.min()} .. {x.date.max()}; "
          f"file {w.shape}")
    if not history:   # first-seen record only from live runs (history values are revised, not first releases)
        fs = x.rename(columns={"releaseState": "release"})[["date", "station", "value", "release"]].copy()
        fs.insert(2, "first_seen_utc", NOW_S)
        append_rows(OUT / "foen_q_first_seen.csv", fs, ["date", "station"])
    availability("foen", x.date.max())


WT_DAILY = ('query($a:AWSDateTime!,$b:AWSDateTime!%s){ water { observations { data_1day_mean(where:{%s '
            'parameterName:{_eq:"WT"}, timestamp:{_gte:$a,_lt:$b}}) { timestamp value releaseState station { no } } } } }')


def foen_wt(history, start):
    """Daily mean water temperature, all stations that measure WT (same API and layout as foen(); opt-in part)."""
    a = (NOW - timedelta(days=21)).strftime("%Y-%m-%dT00:00:00Z")
    b = (NOW + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00Z")
    x = _q_rows(gql(WT_DAILY % ("", ""), {"a": a, "b": b}))   # recent window: ~80 stations x 22 days < 10 000 rows
    if history:
        rows, h0 = [], f"{start}T00:00:00Z"
        st = sorted(x.station.unique()) if len(x) else []
        mid = (pd.Timestamp(h0) + (pd.Timestamp(b) - pd.Timestamp(h0)) / 2).strftime("%Y-%m-%dT00:00:00Z")
        for k, no in enumerate(st):
            if k % 20 == 0:
                print(f"  FOEN WT history: station {k}/{len(st)}", flush=True)
            try:
                rows += [_q_rows(gql(WT_DAILY % (",$s:String!", "station:{no:{_eq:$s}},"), {"a": u, "b": v, "s": no}))
                         for u, v in ((h0, mid), (mid, b))]
            except RuntimeError as e:
                print("  FAILED WT station", no, str(e)[:60])
            time.sleep(0.3)
        x = pd.concat([r for r in rows if len(r)] + [x]) if rows else x
    if x.empty:
        print("  FOEN WT: no rows"); return
    x["value"] = pd.to_numeric(x["value"], errors="coerce")
    w = x.pivot_table(index="date", columns="station", values="value", aggfunc="max")
    w = merge_wide(OUT / "foen_wt_daily.csv", w)
    print(f"  FOEN WT daily: {x.station.nunique()} stations, {x.date.min()} .. {x.date.max()}; file {w.shape}")
    if not history:
        fs = x.rename(columns={"releaseState": "release"})[["date", "station", "value", "release"]].copy()
        fs.insert(2, "first_seen_utc", NOW_S)
        append_rows(OUT / "foen_wt_first_seen.csv", fs, ["date", "station"])
    availability("foen_wt", x.date.max())


# ---------------------------------------------------------------- FOEN forecasts
HYD = "https://www.hydrodaten.admin.ch"


def _split_band(xs, ys):
    """A filled band trace goes forward along one edge and back along the other."""
    t = pd.to_datetime(xs, utc=True)
    k = next((i for i in range(1, len(t)) if t[i] < t[i - 1]), None)
    if k is None:
        return None
    a = pd.Series(ys[:k], index=t[:k], dtype=float)
    b = pd.Series(ys[k:], index=t[k:], dtype=float)
    b = b[~b.index.duplicated()].sort_index()
    a = a[~a.index.duplicated()]
    return pd.concat([a, b.reindex(a.index)], axis=1).min(axis=1), pd.concat([a, b.reindex(a.index)], axis=1).max(axis=1)


def forecast_stations():
    r = get(HYD + "/web-hydro-maps/hydro_sensor_pq_forecast.geojson")
    nos = set()
    for f in r.json().get("features", []):
        for v in (f.get("properties") or {}).values():
            if isinstance(v, (str, int)) and re.fullmatch(r"\d{4}", str(v)):
                nos.add(str(v))
    return sorted(nos)


def fcst():
    nos = forecast_stations()
    print(f"  FOEN forecast stations: {len(nos)}")
    out = []
    for no in nos:
        try:
            j = get(f"{HYD}/plots/q_forecast/{no}_q_forecast_de.json", tries=2).json()
        except RuntimeError:
            continue
        lay = j["plot"].get("layout", {})
        ann = " ".join(a.get("text", "") for a in lay.get("annotations", []))
        m = re.search(r"(\d{2}\.\d{2}\.\d{2}) (\d{2}:\d{2})", ann)
        if not m:
            continue
        issue = pd.Timestamp(datetime.strptime(" ".join(m.groups()), "%d.%m.%y %H:%M")).tz_localize(
            "Europe/Zurich").tz_convert("UTC")
        cols = {}
        mins, maxs = [], []
        for tr in j["plot"].get("data", []):
            name, xs, ys = tr.get("name") or "", tr.get("x") or [], tr.get("y") or []
            if not xs:
                continue
            if name == "Median":
                cols["q_median"] = pd.Series(ys, index=pd.to_datetime(xs, utc=True), dtype=float)
            elif name.startswith("25"):
                band = _split_band(xs, ys)
                if band:
                    cols["q_p25"], cols["q_p75"] = band
            elif name.startswith("Min"):
                s = pd.Series(ys, index=pd.to_datetime(xs, utc=True), dtype=float)
                (mins if not mins else maxs).append(s)
        if mins and maxs:
            mm = pd.concat([mins[0], maxs[0]], axis=1)
            cols["q_min"], cols["q_max"] = mm.min(axis=1), mm.max(axis=1)
        if "q_median" not in cols:
            continue
        h = pd.DataFrame(cols)
        h = h[h.index >= issue]
        day = h.index.tz_convert("Europe/Zurich").strftime("%Y-%m-%d")
        d = h.groupby(day).mean()
        d["n"] = h.groupby(day).size()
        d.index.name = "date"
        d = d.reset_index()
        d.insert(0, "station", no)
        d.insert(0, "issue_utc", issue.strftime("%Y-%m-%dT%H:%M:%SZ"))
        out.append(d)
        time.sleep(0.5)
    if not out:
        print("  FOEN forecasts: none parsed"); return
    f = pd.concat(out)
    for c in ["q_median", "q_p25", "q_p75", "q_min", "q_max"]:
        if c in f:
            f[c] = f[c].round(3)
    append_rows(OUT / "foen_q_forecast_archive.csv", f, ["issue_utc", "station", "date"])
    print(f"  FOEN forecasts: {f.station.nunique()} stations, issues {f.issue_utc.min()} .. {f.issue_utc.max()}, "
          f"days {f.date.min()} .. {f.date.max()}")
    availability("fcst", f.issue_utc.max())


# ---------------------------------------------------------------- MeteoSwiss
OGD = "https://data.geo.admin.ch/ch.meteoschweiz."
MS_PARAMS = {"hs": ("htoautd0", "hto000d0"), "hn": ("hns000d0",), "rr": ("rre150d0",), "ta": ("tre200d0",)}


def meteoswiss(history, start):
    stations = []
    for coll in ["ogd-smn", "ogd-nime"]:
        s = pd.read_csv(io.BytesIO(get(f"{OGD}{coll}/{coll}_meta_stations.csv").content), sep=";", encoding="latin-1")
        s["collection"] = coll
        stations.append(s)
    st = pd.concat(stations)
    st = st[(st.station_height_masl >= 1000) & st.station_canton.isin(ALPINE_CANTONS)]
    keep = ["station_abbr", "station_name", "station_canton", "station_height_masl", "station_coordinates_wgs84_lat",
            "station_coordinates_wgs84_lon", "station_data_since", "collection"]
    st[[c for c in keep if c in st.columns]].to_csv(OUT / "meteoswiss_stations.csv", index=False)
    print(f"  MeteoSwiss alpine stations >= 1000 m: {len(st)}")
    frames = {k: {} for k in MS_PARAMS}
    for k, r in enumerate(st.itertuples()):
        if k % 25 == 0:
            print(f"  MeteoSwiss: station {k}/{len(st)}", flush=True)
        a = r.station_abbr.lower()
        parts = ["d_historical", "d_recent"] if history else ["d_recent"]
        dfs = []
        for p in parts:
            try:
                c = get(f"{OGD}{r.collection}/{a}/{r.collection}_{a}_{p}.csv", tries=3).content
            except RuntimeError:
                continue
            dfs.append(pd.read_csv(io.BytesIO(c), sep=";", encoding="latin-1"))
        if not dfs:
            continue
        x = pd.concat(dfs)
        x["date"] = pd.to_datetime(x["reference_timestamp"], format="%d.%m.%Y %H:%M").dt.normalize()   # a few rows carry a time
        x = x[x.date >= pd.Timestamp(start)].drop_duplicates("date", keep="last").set_index("date")
        for k, codes in MS_PARAMS.items():
            for code in codes:
                if code in x and x[code].notna().any():
                    frames[k][r.station_abbr] = pd.to_numeric(x[code], errors="coerce")
                    break
        time.sleep(0.2)
    last = None
    for k, cols in frames.items():
        if not cols:
            continue
        w = merge_wide(OUT / f"meteoswiss_{k}_daily.csv", pd.DataFrame(cols))
        lk = w.dropna(how="all").index.max()
        last = max(last, lk) if last else lk
        print(f"  MeteoSwiss {k}: {len(cols)} stations, file {w.shape}, {w.index.min()} .. {lk}")
    availability("snow", last)


# ---------------------------------------------------------------- SLF
SLF = "https://measurement-api.slf.ch/public/api"


def slf():
    try:
        d = pd.DataFrame(get(f"{SLF}/imis/daily-snow", params={"period_in_days": 7}).json())
    except RuntimeError:
        d = pd.DataFrame(get(f"{SLF}/imis/daily-snow").json())
    if len(d):
        d["fetched_utc"] = NOW_S
        a = append_rows(OUT / "slf_imis_daily_snow.csv", d, ["station_code", "measure_date"])
        print(f"  SLF IMIS daily snow: {d.station_code.nunique()} stations, {d.measure_date.min()} .. "
              f"{d.measure_date.max()}; archive rows {len(a)}")
        availability("slf_imis", d.measure_date.max())
    p = pd.DataFrame(get(f"{SLF}/study-plot/measurements").json())
    if len(p):
        p["fetched_utc"] = NOW_S
        a = append_rows(OUT / "slf_study_plot_daily.csv", p, ["station_code", "measure_date"])
        print(f"  SLF study plots: {p.station_code.nunique()} stations, {p.measure_date.min()} .. "
              f"{p.measure_date.max()}; archive rows {len(a)}")
        availability("slf_study_plot", p.measure_date.max())
    for kind in ["imis", "study-plot"]:
        s = pd.DataFrame(get(f"{SLF}/{kind}/stations").json())
        s.to_csv(OUT / f"slf_{kind.replace('-', '_')}_stations.csv", index=False)


# ---------------------------------------------------------------- ERA5-Land and snow forecasts (Open-Meteo)
ERA_VARS = {   # name: (Open-Meteo model, daily variable). ERA5-Land on Open-Meteo has snow depth but no snow water
    # equivalent, snowfall or precipitation (all null, probe 5 Dec 2026): those come from ERA5 (0.25°).
    "snowdepth": ("era5_land", "snow_depth_mean"), "t2m": ("era5_land", "temperature_2m_mean"),
    "snowfall": ("era5", "snowfall_sum"), "precip": ("era5", "precipitation_sum")}


def era5(history, start):
    pd.DataFrame([{"point": k, "region": v[0], "lat": v[1], "lon": v[2]} for k, v in POINTS.items()]).to_csv(
        OUT / "points.csv", index=False)
    s = date.fromisoformat(start) if history else date.today() - timedelta(days=40)
    e = date.today() - timedelta(days=1)
    cols = {k: {} for k in ERA_VARS}
    for n, (_, lat, lon) in POINTS.items():
        for model in ("era5_land", "era5"):
            names = [k for k, v in ERA_VARS.items() if v[0] == model]
            try:
                j = get("https://archive-api.open-meteo.com/v1/archive", params={
                    "latitude": lat, "longitude": lon, "start_date": s.isoformat(), "end_date": e.isoformat(),
                    "models": model, "daily": ",".join(ERA_VARS[k][1] for k in names), "timezone": "GMT"}).json()
            except RuntimeError as ex:
                print("  FAILED era5", n, model, ex); continue
            for k in names:
                cols[k][n] = pd.Series(j["daily"][ERA_VARS[k][1]], index=pd.to_datetime(j["daily"]["time"]), dtype=float)
            time.sleep(1.0 if history else 0.3)
    last = None
    for k, c in cols.items():
        if not c:
            continue
        w = pd.DataFrame(c).dropna(how="all")
        w = merge_wide(OUT / f"era5land_{k}_daily.csv" if ERA_VARS[k][0] == "era5_land" else OUT / f"era5_{k}_daily.csv", w)
        lk = w.dropna(how="all").index.max()
        last = lk if last is None else min(last, lk)
        print(f"  {ERA_VARS[k][0]} {k}: {len(c)} points, file {w.shape}, {w.index.min()} .. {lk}")
    availability("era5", last)
    # Forecast of the same drivers, archived with its issue time (Open-Meteo best-match models, 10 days)
    out = []
    for n, (_, lat, lon) in POINTS.items():
        try:
            j = get("https://api.open-meteo.com/v1/forecast", params={
                "latitude": lat, "longitude": lon, "hourly": "snow_depth_water_equivalent,snow_depth",
                "daily": "snowfall_sum,precipitation_sum,temperature_2m_mean", "forecast_days": 10,
                "timezone": "GMT"}).json()
        except RuntimeError:
            continue
        hr = pd.Series(j["hourly"]["snow_depth_water_equivalent"], index=pd.to_datetime(j["hourly"]["time"]),
                       dtype=float)
        dd = pd.DataFrame({"date": pd.to_datetime(j["daily"]["time"]).strftime("%Y-%m-%d"),
                           "snowfall_cm": j["daily"]["snowfall_sum"], "precip_mm": j["daily"]["precipitation_sum"],
                           "t2m_c": j["daily"]["temperature_2m_mean"]})
        dd["swe_mm"] = dd["date"].map(hr[hr.index.hour == 0].rename(lambda t: t.strftime("%Y-%m-%d")))
        sd = pd.Series(j["hourly"]["snow_depth"], index=pd.to_datetime(j["hourly"]["time"]), dtype=float)
        dd["snowdepth_m"] = dd["date"].map(sd.groupby(sd.index.strftime("%Y-%m-%d")).mean())
        dd.insert(0, "point", n)
        dd.insert(0, "issue_utc", NOW_S)
        out.append(dd)
        time.sleep(0.3)
    if out:
        f = pd.concat(out)
        append_rows(OUT / "snow_forecast_archive.csv", f, ["issue_utc", "point", "date"])
        print(f"  snow forecast: {f.point.nunique()} points, {f.date.min()} .. {f.date.max()}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--parts", nargs="*", default=["foen", "fcst", "snow", "slf", "era5"])
    ap.add_argument("--history", action="store_true")
    ap.add_argument("--start", default="2010-01-01")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    rc = 0
    for p in a.parts:
        t0 = time.time()
        print(f"== {p}", flush=True)
        try:
            {"foen": lambda: foen(a.history, a.start), "fcst": fcst,
             "foen_wt": lambda: foen_wt(a.history, a.start),
             "snow": lambda: meteoswiss(a.history, a.start), "slf": slf,
             "era5": lambda: era5(a.history, a.start)}[p]()
        except Exception as e:   # one source down must not stop the others
            print(f"::error::{p} failed: {type(e).__name__} {str(e)[:160]}")
            rc = 1
        print(f"   {p}: {time.time() - t0:.0f} s", flush=True)
    raise SystemExit(rc)


if __name__ == "__main__":
    main()
