#!/usr/bin/env python3
"""Inputs for plant limits: river water temperature at nuclear sites, Rhine gauges and the Kaub forecast, EDF
unavailabilities and REMIT messages (heat / low-flow warnings). Added 21 Dec 2026 (thread "Collect river and Rhine data
for plant limits"; heatwave nuclear derating + Rhine low-water coal terms of the country ensembles).

Every live value is stored with first_seen_utc = the run that first saw it (an upper bound of its publication time), so
backtests can use only what was known at the issue time. History backfills leave first_seen_utc empty where the source
gives no publication time: use those rows with the source's own lag, never as if known in real time.

Parts (default: all live parts; --history adds the backfill of the parts that have one):
  pegel_fc   Pegelonline WV water-level forecasts (BfG, 2-hourly steps, ~4 days) at Kaub, Koblenz, Köln,
             Duisburg-Ruhrort, Emmerich (no WV series for Maxau / Mannheim / Bingen). Archive starts now (the API serves
             only the latest issue).
               data/rivers/pegelonline_wv_forecast_archive.csv   gauge, initialized, timestamp, value_cm, type,
                                                                 first_seen_utc
  pegel_hist Pegelonline long-term raw data (unchecked, 15-min, since 2000): water level W at Kaub, Maxau, Mannheim,
             Bingen, Köln, Duisburg-Ruhrort, discharge Q at Kaub, Maxau, Köln, from --start (default 2015-01-01).
             Hourly means; the daily file of collect_rivers.py is filled for the days it lacks (same layout).
               data/rivers/pegelonline_w_hourly.csv, pegelonline_q_hourly.csv   ts_utc, one column per gauge
               data/rivers/pegelonline_w_daily.csv                              (existing rows kept)
             Live runs refresh the last 3 days of the hourly files from the REST API.
  pegel_wt   Pegelonline water temperature WT (only 31 days served): Rhine at Köln, Mosel at Ruwer (downstream of
             Cattenom). Daily mean / max, archive starts now.
               data/river_temp/pegelonline_wt_daily.csv          date, station, wt_mean, wt_max, n, first_seen_utc
  hubeau     Hub'Eau "température des cours d'eau" (Naïades, Licence Ouverte 2.0): hourly water temperature at the
             Rhône / Loire / Vienne / Garonne / Seine stations near EDF plants (list STATIONS_FR). Published with a lag
             of weeks to months, and several stations have stopped; Moselle and Meuse stations have no data after 2010.
               data/river_temp/hubeau_temp.csv                   station, ts (date + hour as served), temp_c,
                                                                 first_seen_utc (empty for the backfill)
               data/river_temp/hubeau_stations.csv
  hubeau_q   (21 Dec 2026, user: fresh inputs) Hub'Eau hydrometry (Licence Ouverte 2.0), river FLOW at the gauge next to
             each river-cooled EDF plant (list STATIONS_Q). Daily mean QmnJ (m3/s) with the source's production time
             date_prod (the day-D mean is produced at about D+1 22:45 UTC, so at a D−1 morning issue the last daily
             mean is D−3), and real-time flow (observations_tr, 5–60 min, ~1 h late) as hourly means with first-seen
             time. History of the daily means from --start; values may be revised later (date_prod = current version).
               data/river_temp/hubeau_q_daily.csv     station, date, q_m3s, date_prod, first_seen_utc
               data/river_temp/hubeau_q_rt_hourly.csv station, ts_utc, q_m3s, n, first_seen_utc
               data/river_temp/hubeau_q_stations.csv
  spw        SPW Wallonia hydrometry (KiWIS): Meuse water temperature at Namur (upstream of Tihange, from Dec 2022) and
             Liège (downstream, from Jan 2018), daily mean and max, hourly mean. Licence not stated on the service
             (SPW open data is usually CC BY 4.0 / ODbL): research use until checked.
               data/river_temp/spw_meuse_temp_hourly.csv         station, ts_utc, temp_c, first_seen_utc
               data/river_temp/spw_meuse_temp_daily.csv          station, date, temp_mean, temp_max, first_seen_utc
  edf_unav   EDF SA unavailabilities (opendata.edf.fr, Licence Ouverte 2.0), every version with its publication time
             (date_de_publication), all fleets; types include planned / forced outages and the PMIN / aFRR chronicles;
             heat / environmental limits are in information_complementaire ("contraintes environnementales",
             "prévisions de température"). History: the "since 2015" dataset (to its last refresh, Sep 2026), live: the
             current dataset. A row is (identifiant, numero_de_version, status); a status change adds a row.
               data/edf/history/unavailability_<publication year>.csv    backfill, first_seen_utc empty (~122 MB)
               data/edf/live/unavailability_<publication month>.csv      live, rows published in the last 120 days
  edf_msgs   EDF SA REMIT / transparency messages (opendata.edf.fr, from Nov 2024; refreshed every 2 h from the edf.fr
             feed): heat warnings ("températures élevées du Rhône ... restrictions de production"), low-flow support,
             market notices, with their publication time.
               data/edf/remit_messages.csv     identifiant, published_utc, status, description, link, first_seen_utc
             (the source repeats a message with reformatted text: a row is identifiant + status + time + text)

Each run appends to data/river_temp/availability.csv: run_utc, part, rows added, last value time.
Logs print counts and dates only.

    python collect_plant_limits.py                               # live parts
    python collect_plant_limits.py --parts pegel_hist hubeau edf_unav --history --start 2015-01-01
"""
import argparse
import io
import os
import re
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
RIV = DATA_HOME / "data" / "rivers"
RT = DATA_HOME / "data" / "river_temp"
EDF = DATA_HOME / "data" / "edf"
S = requests.Session()
S.headers["User-Agent"] = "collector-public (github.com/SonnyForecast/collector-public)"
NOW = datetime.now(timezone.utc).replace(microsecond=0)
NOW_S = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")

PEGEL = "https://www.pegelonline.wsv.de/webservices/rest-api/v2/stations"
PEGEL_DL = "https://pegelonline.wsv.de/gast/download"
WV_GAUGES = ["KAUB", "KOBLENZ", "KÖLN", "DUISBURG-RUHRORT", "EMMERICH"]
W_GAUGES = ["KAUB", "MAXAU", "MANNHEIM", "BINGEN", "KÖLN", "DUISBURG-RUHRORT"]
Q_GAUGES = ["KAUB", "MAXAU", "KÖLN"]
WT_GAUGES = ["KÖLN", "Ruwer"]
HUBEAU = "https://hubeau.eaufrance.fr/api/v1/temperature"
# Hub'Eau stations with data from 2015 on near river-cooled EDF plants (checked 21 Dec 2026); plant in the comment
STATIONS_FR = {
    "06065700": "Rhône at Pougny (upstream Bugey; to 2015)",
    "06113500": "Rhône at Pierrelatte (Tricastin; to 2016)",
    "06121500": "Rhône at Roquemaure (downstream Tricastin)",
    "06131550": "Rhône at Arles (downstream of all Rhône plants)",
    "04051850": "Loire at Muides (Saint-Laurent)",
    "04056000": "Loire at Villandry (upstream Chinon; to 2016)",
    "04103200": "Loire at Saint-Mathurin (downstream Chinon; to 2019)",
    "04134700": "Loire at Montjean (downstream Chinon)",
    "04082500": "Vienne at Valdivienne (Civaux; to 2015)",
    "05174000": "Garonne upstream of the Ariège (upstream Golfech)",
    "05154250": "Garonne at Bourret (upstream Golfech; to 2023)",
    "05152000": "Garonne at Saint-Aignan (upstream Golfech; to 2024)",
    "05117000": "Garonne at Lamagistère (Golfech; to 2017)",
    "03174000": "Seine at Poses (downstream Nogent)",
}
HUBEAU_Q = "https://hubeau.eaufrance.fr/api/v2/hydrometrie"
STATIONS_Q = {   # gauge next to each river-cooled plant with live data (checked 21 Dec 2026)
    "V163002002": "Rhône at Lagnieu (Bugey)",
    "V303002001": "Rhône at Ternay CNR (upstream St-Alban; daily only)",
    "V344000102": "Rhône at Saint-Rambert-d'Albon (St-Alban; from 2023)",
    "V453001002": "Rhône at Viviers (Cruas)",
    "V457001001": "Rhône at Bourg-Saint-Andéol (Tricastin)",
    "K418001010": "Loire at Gien (Belleville, Dampierre)",
    "K447001001": "Loire at Blois (Saint-Laurent)",
    "L800001020": "Loire at Saumur (Chinon)",
    "L140061001": "Vienne at Lussac-les-Châteaux (Civaux)",
    "O614001001": "Garonne at Lamagistère (Golfech)",
    "A850061001": "Moselle at Uckange (Cattenom)",
    "B720000001": "Meuse at Chooz (Chooz)",
    "H170001001": "Seine at Pont-sur-Seine (Nogent)",
}
KIWIS = "https://hydrometrie.wallonie.be/services/KiWIS/KiWIS"
SPW_STATIONS = {"8001": "Meuse at Namur (upstream Tihange)", "7102": "Meuse at Liège (downstream Tihange)"}
EDF_API = "https://opendata.edf.fr/data-fair/api/v1/datasets"
EDF_CUR = "indisponibilites-des-moyens-de-production-edf-sa"
EDF_HIST = "historique-des-indisponibilites-des-moyens-de-production-de-edf-sa-depuis-2015"
LIVE_DAYS = 120
EDF_MSG = "publications-transparence-et-remit-liste-des-messages-edf-sa"


def get(url, tries=5, **kw):
    last = ""
    for i in range(tries):
        try:
            r = S.get(url, timeout=300, **kw)
            if r.status_code == 200:
                return r
            last = str(r.status_code)
            if r.status_code in (400, 404):
                break
        except requests.RequestException as e:
            last = type(e).__name__
        time.sleep(60 * (i + 1) if last == "429" else 10 * (i + 1))
    raise RuntimeError(f"gave up ({last})")


def append_rows(path, df, key):
    """Append rows whose key is new; existing rows (and their first_seen_utc) are never changed. Returns rows added."""
    path.parent.mkdir(parents=True, exist_ok=True)
    df = df.astype(str).replace({"nan": "", "None": "", "NaT": ""})
    n0 = 0
    if path.exists():
        old = pd.read_csv(path, dtype=str, keep_default_na=False)
        n0 = len(old)
        df = pd.concat([old, df])
    df = df.drop_duplicates(key, keep="first")
    df.to_csv(path, index=False)
    return len(df) - n0


def availability(part, added, last):
    RT.mkdir(parents=True, exist_ok=True)
    f = RT / "availability.csv"
    pd.DataFrame([{"run_utc": NOW_S, "part": part, "rows_added": added, "last": last}]).to_csv(
        f, mode="a", header=not f.exists(), index=False)
    print(f"  {part}: {added} new rows, last value {last}")


def merge_wide(path, new):
    """Wide hourly file: new values overwrite old ones for the same ts/column; old rows kept."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = new.copy()
    new.index = pd.DatetimeIndex(new.index).strftime("%Y-%m-%dT%H:%MZ")
    new.index.name = "ts_utc"
    if path.exists():
        old = pd.read_csv(path, index_col=0)
        new = new.combine_first(old)
    new = new.groupby(level=0).last().sort_index()
    new[sorted(new.columns)].to_csv(path, float_format="%.1f")
    return new


# ---------------------------------------------------------------- Pegelonline
def pegel_fc(history, start):
    rows = []
    for g in WV_GAUGES:
        try:
            m = pd.DataFrame(get(f"{PEGEL}/{requests.utils.quote(g)}/WV/measurements.json").json())
        except Exception as e:
            print("  FAILED WV", g, str(e)[:80]); continue
        if m.empty:
            continue
        m.insert(0, "gauge", g)
        rows.append(m)
        time.sleep(1)
    if not rows:
        raise RuntimeError("no WV forecast from any gauge")
    x = pd.concat(rows).rename(columns={"value": "value_cm"})
    for c in ("initialized", "timestamp"):
        x[c] = pd.to_datetime(x[c], utc=True).dt.strftime("%Y-%m-%dT%H:%MZ")
    x["first_seen_utc"] = NOW_S
    x = x[["gauge", "initialized", "timestamp", "value_cm", "type", "first_seen_utc"]]
    n = append_rows(RIV / "pegelonline_wv_forecast_archive.csv", x, ["gauge", "initialized", "timestamp"])
    availability("pegel_fc", n, x.initialized.max())


def _uuids():
    st = get(f"{PEGEL}.json").json()
    return {s["shortname"]: s["uuid"] for s in st}


def _pegel_download(uuid, param, a, b):
    """Long-term raw data (CSV, legal time Europe/Berlin) as a Series indexed in UTC."""
    S.get(f"{PEGEL_DL}/modal", params={"uuid": uuid, "parameter": param}, timeout=60)   # session cookie
    r = None
    for i in range(4):
        try:
            r = S.post(f"{PEGEL_DL}/prepare", data={"uuid": uuid, "parameter": param, "start": a, "end": b,
                                                     "format": "csv", "progressId": f"cp{int(time.time())}"},
                       timeout=600)
            if r.ok and r.headers.get("Content-Type", "").startswith("application/json"):
                break
        except requests.RequestException:
            pass
        time.sleep(20 * (i + 1))
    else:
        raise RuntimeError("download prepare failed")
    z = zipfile.ZipFile(io.BytesIO(get("https://pegelonline.wsv.de" + r.json()["downloadUrl"]).content))
    name = next(n for n in z.namelist() if n.endswith(".csv"))
    txt = z.read(name).decode("utf-8", errors="replace")
    body = "\n".join(line for line in txt.splitlines() if not line.startswith("#") and "=" not in line)
    d = pd.read_csv(io.StringIO(body), sep=";", decimal=",")
    t = pd.to_datetime(d["timestamp"], format="%Y-%m-%d %H:%M")
    v = pd.to_numeric(d["value"], errors="coerce")
    v[v <= -777] = float("nan")
    # legal time: the repeated hour at the end of DST is ambiguous; infer from order, drop what cannot be placed
    t = t.dt.tz_localize("Europe/Berlin", ambiguous="infer", nonexistent="NaT")
    s = pd.Series(v.values, index=t).dropna()
    return s[s.index.notna()].tz_convert("UTC")


def _daily_from(s, gauge):
    loc = s.tz_convert("Europe/Berlin")
    d = loc.groupby(loc.index.date).agg(["mean", "min", "count"]).reset_index()
    d.columns = ["date", "w_cm_mean", "w_cm_min", "n"]
    d["gauge"] = gauge
    return d[d.n >= 90]


def pegel_hist(history, start):
    if not history:   # live: last 3 days from the REST API keep the hourly files current
        out_w, out_q = {}, {}
        for g in W_GAUGES:
            for p, out in (("W", out_w), ("Q", out_q)):
                if p == "Q" and g not in Q_GAUGES:
                    continue
                try:
                    m = pd.DataFrame(get(f"{PEGEL}/{requests.utils.quote(g)}/{p}/measurements.json",
                                         params={"start": "P3D"}).json())
                except Exception as e:
                    print("  FAILED", p, g, str(e)[:80]); continue
                if len(m):
                    out[g] = pd.Series(m.value.values, index=pd.to_datetime(m.timestamp, utc=True)).resample("1h").mean()
                time.sleep(1)
        for out, f in ((out_w, "pegelonline_w_hourly.csv"), (out_q, "pegelonline_q_hourly.csv")):
            if out and (RIV / f).exists():   # the files are created by the backfill
                w = merge_wide(RIV / f, pd.DataFrame(out))
                availability("pegel_hist", len(out), w.index.max())
        return
    uu = _uuids()
    y0, y1 = int(start[:4]), NOW.year
    for p, gauges, f in (("W", W_GAUGES, "pegelonline_w_hourly.csv"), ("Q", Q_GAUGES, "pegelonline_q_hourly.csv")):
        cols, daily = {}, []
        for g in gauges:
            parts = []
            for y in range(y0, y1 + 1, 3):   # 3-year pieces keep each prepared file small
                a = max(start, f"{y}-01-01")
                b = min(f"{y + 2}-12-31", NOW.strftime("%Y-%m-%d"))
                try:
                    parts.append(_pegel_download(uu[g], p, a, b))
                except Exception as e:
                    print("  FAILED", p, g, a, str(e)[:80])
                time.sleep(3)
            if not parts:
                continue
            s = pd.concat(parts).sort_index()
            s = s[~s.index.duplicated(keep="last")]
            cols[g] = s.resample("1h").mean()
            if p == "W":
                daily.append(_daily_from(s, g))
            print(f"  {p} {g}: {len(s)} values, {s.index.min().date()} .. {s.index.max().date()}", flush=True)
        if cols:
            w = merge_wide(RIV / f, pd.DataFrame(cols))
            availability(f"pegel_hist_{p}", len(w), w.index.max())
        if daily:   # fill only days the daily file lacks (rows from the live REST collector win)
            d = pd.concat(daily)
            d["date"] = d.date.astype(str)
            fp = RIV / "pegelonline_w_daily.csv"
            if fp.exists():
                d = pd.concat([pd.read_csv(fp), d]).drop_duplicates(["date", "gauge"], keep="first")
            d.sort_values(["gauge", "date"]).round(1)[["date", "gauge", "w_cm_mean", "w_cm_min", "n"]].to_csv(
                fp, index=False)
            print(f"  daily file: {d.gauge.nunique()} gauges, {d.date.min()} .. {d.date.max()}")


def pegel_wt(history, start):
    rows = []
    for g in WT_GAUGES:
        try:
            m = pd.DataFrame(get(f"{PEGEL}/{requests.utils.quote(g)}/WT/measurements.json",
                                 params={"start": "P31D"}).json())
        except Exception as e:
            print("  FAILED WT", g, str(e)[:80]); continue
        if m.empty:
            continue
        t = pd.to_datetime(m.timestamp, utc=True).dt.tz_convert("Europe/Berlin")
        d = m.groupby(t.dt.date).value.agg(["mean", "max", "count"]).reset_index()
        d.columns = ["date", "wt_mean", "wt_max", "n"]
        d = d[d.n >= 90].copy()   # complete days only (15-min values)
        d.insert(1, "station", g)
        rows.append(d)
        time.sleep(1)
    if not rows:
        raise RuntimeError("no WT data")
    x = pd.concat(rows)
    x["wt_mean"] = x.wt_mean.round(2)
    x["first_seen_utc"] = NOW_S
    n = append_rows(RT / "pegelonline_wt_daily.csv", x, ["date", "station"])
    availability("pegel_wt", n, str(x.date.max()))


# ---------------------------------------------------------------- Hub'Eau (France)
def _hubeau_rows(code, a, b):
    out, page = [], 1
    while True:
        j = get(f"{HUBEAU}/chronique", params={"code_station": code, "date_debut_mesure": a, "date_fin_mesure": b,
                                               "size": 20000, "page": page, "format": "json",
                                               "fields": "code_station,date_mesure_temp,heure_mesure_temp,resultat"}).json()
        out += j.get("data", [])
        if not j.get("next") or not j.get("data"):
            break
        page += 1
    return pd.DataFrame(out)


def hubeau(history, start):
    st = pd.DataFrame(get(f"{HUBEAU}/station", params={"code_station": ",".join(STATIONS_FR), "size": 100,
                                                        "format": "json"}).json()["data"])
    if len(st):
        keep = [c for c in ("code_station", "libelle_station", "libelle_cours_eau", "longitude", "latitude",
                            "date_maj_infos") if c in st]
        st = st[keep].copy()
        st["note"] = st.code_station.map(STATIONS_FR)
        RT.mkdir(parents=True, exist_ok=True)
        st.to_csv(RT / "hubeau_stations.csv", index=False)
    frames = []
    for code in STATIONS_FR:
        if history:
            for y in range(int(start[:4]), NOW.year + 1):   # one year per request keeps under the 20 000-row cap
                frames.append(_hubeau_rows(code, f"{y}-01-01", f"{y}-12-31"))
        else:   # data arrive in batches weeks to months late: look back 400 days
            frames.append(_hubeau_rows(code, (NOW - timedelta(days=400)).strftime("%Y-%m-%d"),
                                       NOW.strftime("%Y-%m-%d")))
        time.sleep(0.5)
    x = pd.concat([f for f in frames if len(f)]) if any(len(f) for f in frames) else pd.DataFrame()
    if x.empty:
        availability("hubeau", 0, ""); return
    x["ts"] = x.date_mesure_temp + "T" + x.heure_mesure_temp.str[:5]
    x = x.rename(columns={"code_station": "station", "resultat": "temp_c"})[["station", "ts", "temp_c"]]
    x["temp_c"] = pd.to_numeric(x.temp_c, errors="coerce").round(2)
    x["first_seen_utc"] = "" if history else NOW_S
    n = append_rows(RT / "hubeau_temp.csv", x, ["station", "ts"])
    availability("hubeau", n, x.ts.max())


def _hq_pages(path, params):
    out, url = [], f"{HUBEAU_Q}/{path}"
    while url:
        j = get(url, params=params).json()
        out += j.get("data", [])
        url, params = j.get("next"), None   # cursor paging: the next URL carries the parameters
    return pd.DataFrame(out)


def hubeau_q(history, start):
    st = pd.DataFrame(get(f"{HUBEAU_Q}/referentiel/stations", params={
        "code_station": ",".join(STATIONS_Q), "format": "json", "size": 100,
        "fields": "code_station,libelle_station,libelle_cours_eau,longitude_station,latitude_station"}).json()["data"])
    if len(st):
        st["note"] = st.code_station.map(STATIONS_Q)
        RT.mkdir(parents=True, exist_ok=True)
        st.to_csv(RT / "hubeau_q_stations.csv", index=False)
    a = start if history else (NOW - timedelta(days=10)).strftime("%Y-%m-%d")
    daily, rt = [], []
    for code in STATIONS_Q:
        try:
            d = _hq_pages("obs_elab", {"code_entite": code, "grandeur_hydro_elab": "QmnJ", "date_debut_obs_elab": a,
                                       "size": 20000, "format": "json",
                                       "fields": "code_station,date_obs_elab,resultat_obs_elab,date_prod"})
            if len(d):
                daily.append(d)
            if not history:
                r = _hq_pages("observations_tr", {"code_entite": code, "grandeur_hydro": "Q", "size": 20000,
                                                  "date_debut_obs": (NOW - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                                  "format": "json", "fields": "code_station,date_obs,resultat_obs"})
                if len(r):
                    rt.append(r)
        except Exception as e:
            print("  FAILED hubeau_q", code, str(e)[:80])
        time.sleep(0.5)
    added, last = 0, ""
    if daily:
        d = pd.concat(daily).rename(columns={"code_station": "station", "date_obs_elab": "date"})
        d["q_m3s"] = (pd.to_numeric(d.resultat_obs_elab, errors="coerce") / 1000).round(2)   # served in l/s
        d["first_seen_utc"] = "" if history else NOW_S
        added += append_rows(RT / "hubeau_q_daily.csv", d[["station", "date", "q_m3s", "date_prod", "first_seen_utc"]],
                             ["station", "date", "date_prod"])
        last = d.date.max()
    if rt:
        r = pd.concat(rt)
        r["t"] = pd.to_datetime(r.date_obs, utc=True).dt.floor("1h")
        r["q"] = pd.to_numeric(r.resultat_obs, errors="coerce") / 1000
        h = r.groupby(["code_station", "t"]).q.agg(["mean", "count"]).reset_index()
        h = h[h.t < pd.Timestamp(NOW).floor("1h")]   # complete hours only
        h = pd.DataFrame({"station": h.code_station, "ts_utc": h.t.dt.strftime("%Y-%m-%dT%H:%MZ"),
                          "q_m3s": h["mean"].round(2), "n": h["count"], "first_seen_utc": NOW_S})
        added += append_rows(RT / "hubeau_q_rt_hourly.csv", h, ["station", "ts_utc"])
        last = h.ts_utc.max()
    availability("hubeau_q", added, last)


# ---------------------------------------------------------------- SPW Wallonia (Belgian Meuse)
def _kiwis(**p):
    q = {"service": "kisters", "type": "queryServices", "datasource": 0, "format": "json"}
    q.update(p)
    return get(KIWIS, params=q).json()


def spw(history, start):
    a = f"{start}T00:00:00Z" if history else (NOW - timedelta(days=10)).strftime("%Y-%m-%dT00:00:00Z")
    hourly, daily = [], {}
    for no in SPW_STATIONS:
        ts = _kiwis(request="getTimeseriesList", station_no=no, returnfields="ts_id,ts_name,stationparameter_name")
        ids = {r[1]: r[0] for r in ts[1:] if r[2] == "Température Eau"}
        for name, kind in (("10-Temperature.1h.Moyen", "h"), ("20-Temperature.Jour.Moyen", "mean"),
                           ("22-Temperature.Jour.Maximum", "max")):
            if name not in ids:
                continue
            j = _kiwis(request="getTimeseriesValues", ts_id=ids[name], **{"from": a, "to": NOW_S},
                       returnfields="Timestamp,Value")
            v = pd.DataFrame(j[0]["data"], columns=["t", "v"]) if j and j[0].get("data") else pd.DataFrame()
            if v.empty:
                continue
            t = pd.to_datetime(v.t, utc=True)
            v["v"] = pd.to_numeric(v.v, errors="coerce").round(2)
            if kind == "h":
                hourly.append(pd.DataFrame({"station": no, "ts_utc": t.dt.strftime("%Y-%m-%dT%H:%MZ"),
                                            "temp_c": v.v}))
            else:   # daily values are stamped at local midnight: keep the local day
                dd = t.dt.tz_convert("Europe/Brussels").dt.strftime("%Y-%m-%d")
                daily.setdefault(no, {})[kind] = pd.Series(v.v.values, index=dd.values)
            time.sleep(0.5)
    fs = "" if history else NOW_S
    added, last = 0, ""
    if hourly:
        h = pd.concat(hourly).dropna()
        h["first_seen_utc"] = fs
        added += append_rows(RT / "spw_meuse_temp_hourly.csv", h, ["station", "ts_utc"])
        last = h.ts_utc.max()
    rows = []
    for no, k in daily.items():
        d = pd.DataFrame({"temp_mean": k.get("mean"), "temp_max": k.get("max")})
        d.index.name = "date"
        d = d.reset_index()
        d.insert(0, "station", no)
        rows.append(d)
    if rows:
        d = pd.concat(rows)
        d = d[d.date < NOW.strftime("%Y-%m-%d")]   # today's value is still growing: complete days only
        d["first_seen_utc"] = fs
        added += append_rows(RT / "spw_meuse_temp_daily.csv", d, ["station", "date"])
    availability("spw", added, last)


# ---------------------------------------------------------------- EDF
def _edf_lines(ds, size=10000):
    url, out = f"{EDF_API}/{ds}/lines", []
    params = {"size": size, "sort": "_i"}
    while url:
        j = get(url, params=params).json()
        out += j.get("results", [])
        url, params = j.get("next"), None
        if len(out) % 50000 < size:
            print(f"  {ds[:30]}: {len(out)}/{j.get('total')}", flush=True)
        time.sleep(0.5)
    return pd.DataFrame(out)


def _utc(s):
    return pd.to_datetime(s, utc=True, errors="coerce").dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def edf_unav(history, start):
    x = _edf_lines(EDF_HIST) if history else _edf_lines(EDF_CUR)
    if x.empty:
        raise RuntimeError("no EDF unavailability rows")
    x = x.rename(columns={"date_de_debut": "start_utc", "date_de_fin": "end_utc",
                          "date_de_publication": "published_utc"})
    for c in ("start_utc", "end_utc", "published_utc"):
        x[c] = _utc(x[c])
    for c in ("puissance_maximale_mw", "puissance_disponible_mw"):
        if c not in x:
            x[c] = ""
    x["first_seen_utc"] = "" if history else NOW_S
    cols = ["identifiant", "numero_de_version", "status", "nom", "filiere", "type", "cause", "start_utc", "end_utc",
            "puissance_maximale_mw", "puissance_disponible_mw", "published_utc", "information_complementaire",
            "first_seen_utc"]
    x = x[cols].copy()
    x["information_complementaire"] = x.information_complementaire.fillna("").astype(str).map(
        lambda s: re.sub(r"\s+", " ", s).strip())
    key = ["identifiant", "numero_de_version", "status"]
    added = 0
    if history:   # static backfill, one file per publication year
        x["period"] = x.published_utc.str[:4].fillna("unknown")
        folder = EDF / "history"
    else:   # live: one small file per publication month, so hourly runs rewrite only a few MB. Rows published more
        # than LIVE_DAYS ago are left out (they are in the history files or an earlier live file); the first live
        # rows overlap the end of the history (published 23 Aug - 7 Sep 2026): deduplicate on the key across folders.
        x = x[x.published_utc >= (NOW - timedelta(days=LIVE_DAYS)).strftime("%Y-%m-%d")].copy()
        x["period"] = x.published_utc.str[:7]
        folder = EDF / "live"
    for per, g in x.groupby("period"):
        added += append_rows(folder / f"unavailability_{per}.csv", g.drop(columns="period"), key)
    availability("edf_unav", added, x.published_utc.max())


def edf_msgs(history, start):
    x = _edf_lines(EDF_MSG)
    if x.empty:
        raise RuntimeError("no EDF messages")
    x = x.rename(columns={"published": "published_utc", "statut": "status"})
    x["published_utc"] = _utc(x.published_utc)
    x["status"] = x.status.astype(str).str.strip()
    x["first_seen_utc"] = NOW_S
    x = x[["identifiant", "published_utc", "status", "description", "link", "first_seen_utc"]]
    n = append_rows(EDF / "remit_messages.csv", x, ["identifiant", "status", "published_utc", "description"])
    availability("edf_msgs", n, x.published_utc.max())


PARTS = {"pegel_fc": pegel_fc, "pegel_hist": pegel_hist, "pegel_wt": pegel_wt, "hubeau": hubeau,
         "hubeau_q": hubeau_q, "spw": spw,
         "edf_unav": edf_unav, "edf_msgs": edf_msgs}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--parts", nargs="*", default=list(PARTS))
    ap.add_argument("--history", action="store_true")
    ap.add_argument("--start", default="2015-01-01")
    a = ap.parse_args()
    rc = 0
    for p in a.parts:
        t0 = time.time()
        print(f"== {p}", flush=True)
        try:
            PARTS[p](a.history, a.start)
        except Exception as e:   # one source down must not stop the others
            print(f"::error::{p} failed: {type(e).__name__} {str(e)[:160]}")
            rc = 1
        print(f"   {p}: {time.time() - t0:.0f} s", flush=True)
    raise SystemExit(rc)


if __name__ == "__main__":
    main()
