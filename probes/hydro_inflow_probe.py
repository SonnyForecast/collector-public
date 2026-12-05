#!/usr/bin/env python3
"""Probe free Swiss inflow / snow sources (5 Dec 2026, hydro-inflow thread). Logs: status codes, field names,
counts and date ranges only (no data values)."""
import io, json, sys
import requests
import pandas as pd

S = requests.Session(); S.headers["User-Agent"] = "collector-public probe"
def get(u, **k):
    try:
        r = S.get(u, timeout=90, **k); return r
    except Exception as e:
        print("  ERR", type(e).__name__); return None
def head(name):
    print("\n=====", name, flush=True)

# 1. FOEN GraphQL
head("FOEN data.bafu.admin.ch/api")
API = "https://data.bafu.admin.ch/api"
def gql(q, v=None):
    try:
        r = S.post(API, json={"query": q, "variables": v or {}}, timeout=120)
        j = r.json()
        if "errors" in j: print("  gql errors:", json.dumps(j["errors"])[:600])
        return j.get("data")
    except Exception as e:
        print("  ERR", type(e).__name__, str(e)[:200]); return None
intro = gql('{ __type(name: "WaterObservations") { fields { name } } }')
print("  WaterObservations fields:", intro)
t = gql('{ __schema { queryType { fields { name } } types { name } } }')
if t:
    print("  root:", [f["name"] for f in t["__schema"]["queryType"]["fields"]])
    print("  types:", [x["name"] for x in t["__schema"]["types"] if not x["name"].startswith("__")][:200])
st = gql('{ water { observations { stations(limit: 2000) { no name riverName latitude longitude status coverageFrom coverageTo } } } }')
if st:
    df = pd.DataFrame(st["water"]["observations"]["stations"])
    print("  stations:", len(df), "status:", df["status"].value_counts().to_dict())
    print("  coverageFrom min/max:", df["coverageFrom"].min(), df["coverageFrom"].max())
    df.to_csv("/tmp/foen_stations.csv", index=False)
    print(df[["no","name","riverName","coverageFrom","coverageTo"]].to_string(max_rows=400))
for agg in ["data_1day_mean", "data_1hour_mean"]:
    d = gql('query($s:String!,$a:AWSDateTime!,$b:AWSDateTime!){ water { observations { %s(where:{station:{no:{_eq:$s}}, timestamp:{_gte:$a,_lt:$b}}) { timestamp parameterName unitSymbol releaseState } } } }' % agg,
            {"s": "2009", "a": "2025-11-20T00:00:00Z", "b": "2026-12-06T00:00:00Z"})
    if d:
        x = pd.DataFrame(d["water"]["observations"][agg])
        if len(x):
            print(f"  {agg} st 2009 rows {len(x)} params {x.parameterName.unique().tolist()} units {x.unitSymbol.unique().tolist()} "
                  f"release {x.releaseState.value_counts().to_dict()} ts {x.timestamp.min()} .. {x.timestamp.max()}")
d = gql('query($s:String!,$a:AWSDateTime!,$b:AWSDateTime!){ water { observations { data_1day_mean(where:{station:{no:{_eq:$s}}, timestamp:{_gte:$a,_lt:$b}, parameterName:{_eq:"Q"}}) { timestamp } } } }',
        {"s": "2009", "a": "1990-01-01T00:00:00Z", "b": "1995-01-01T00:00:00Z"})
if d: print("  1990-95 Q daily rows st2009:", len(d["water"]["observations"]["data_1day_mean"]))
lv = gql('{ water { observations { data_live(limit: 5) { stationNo parameterName timestamp releaseStatus } } } }')
print("  live sample:", lv)

# 2. hydrodaten forecast pages
head("hydrodaten forecasts")
for u in ["https://www.hydrodaten.admin.ch/en/seen-und-fluesse/stationen-und-daten/2009",
          "https://www.hydrodaten.admin.ch/plots/p_forecast/2009_p_forecast_de.json",
          "https://www.hydrodaten.admin.ch/plots/q_forecast/2009_q_forecast_de.json",
          "https://www.hydrodaten.admin.ch/plots/p_q_forecast/2009_p_q_forecast_de.json",
          "https://www.hydrodaten.admin.ch/web-hydro-maps/hydro_sensor_q.geojson",
          "https://www.hydrodaten.admin.ch/en/vorhersagen", "https://www.hydrodaten.admin.ch/de/vorhersagen"]:
    r = get(u)
    if r is not None: print(" ", r.status_code, len(r.content), r.headers.get("content-type"), u)
    if r is not None and r.ok and "json" in (r.headers.get("content-type") or ""):
        try: j = r.json(); print("   keys:", list(j)[:20] if isinstance(j, dict) else type(j))
        except Exception: pass
    if r is not None and r.ok and "html" in (r.headers.get("content-type") or ""):
        import re
        links = sorted(set(re.findall(r'(?:href|src)="([^"]*(?:forecast|vorhersage|json|csv)[^"]*)"', r.text)))[:40]
        print("   links:", links)

# 3. MeteoSwiss OGD STAC
head("MeteoSwiss OGD")
r = get("https://data.geo.admin.ch/api/stac/v1/collections?limit=500")
if r is not None and r.ok:
    ids = [c["id"] for c in r.json()["collections"]]
    print("  meteoschweiz collections:", [i for i in ids if "meteoschweiz" in i])
    print("  bafu/slf collections:", [i for i in ids if "bafu" in i and ("hydro" in i or "schnee" in i or "snow" in i) or "slf" in i])
for coll in ["ogd-smn", "ogd-nime", "ogd-smn-precip"]:
    base = f"https://data.geo.admin.ch/ch.meteoschweiz.{coll}/{coll}_meta_parameters.csv"
    r = get(base)
    if r is not None and r.ok:
        p = pd.read_csv(io.BytesIO(r.content), sep=";", encoding="latin-1")
        print(f"  {coll} params {len(p)} cols {list(p.columns)}")
        mask = p.apply(lambda s: s.astype(str).str.contains("snow|Schnee|neige", case=False)).any(axis=1)
        print(p[mask].iloc[:, :6].to_string(max_rows=60))
    r = get(f"https://data.geo.admin.ch/ch.meteoschweiz.{coll}/{coll}_meta_stations.csv")
    if r is not None and r.ok:
        s = pd.read_csv(io.BytesIO(r.content), sep=";", encoding="latin-1")
        print(f"  {coll} stations {len(s)} cols {list(s.columns)}")
        s.to_csv(f"/tmp/{coll}_stations.csv", index=False)
        cols = [c for c in s.columns if any(k in c for k in ["abbr", "name", "canton", "height", "since", "data"])][:8]
        print(s[cols].to_string(max_rows=400))
    r = get(f"https://data.geo.admin.ch/api/stac/v1/collections/ch.meteoschweiz.{coll}/items?limit=3")
    if r is not None and r.ok:
        for it in r.json().get("features", []):
            print("  item", it["id"], sorted(it["assets"])[:12])
r = get("https://data.geo.admin.ch/api/stac/v1/collections/ch.meteoschweiz.ogd-surface-derived-grid/items?limit=5")
if r is not None and r.ok:
    for it in r.json().get("features", []): print("  grid item", it["id"], sorted(it["assets"])[:10])
r = get("https://data.geo.admin.ch/api/stac/v1/collections/ch.meteoschweiz.ogd-surface-derived-grid")
if r is not None and r.ok: print("  grid coll desc:", r.json().get("description", "")[:800])

# 4. SLF measurement API
head("SLF measurement-api")
for u in ["https://measurement-api.slf.ch/", "https://measurement-api.slf.ch/docs", "https://measurement-api.slf.ch/openapi.json",
          "https://measurement-api.slf.ch/public/api/imis/stations", "https://measurement-api.slf.ch/public/api/manual/stations",
          "https://measurement-api.slf.ch/public/api/imis/measurements", "https://measurement-api.slf.ch/public/api/imis/station/WFJ2/measurements",
          "https://measurement-api.slf.ch/public/api/imis/measurements-daily"]:
    r = get(u)
    if r is None: continue
    print(" ", r.status_code, len(r.content), r.headers.get("content-type"), u)
    if r.ok and "json" in (r.headers.get("content-type") or ""):
        j = r.json()
        if isinstance(j, dict):
            print("   keys:", list(j)[:30])
            if "paths" in j: print("   paths:", list(j["paths"])[:80])
        elif isinstance(j, list) and j:
            print("   list len", len(j), "first keys", list(j[0])[:30] if isinstance(j[0], dict) else type(j[0]))

# 5. Open-Meteo ERA5-Land snow
head("Open-Meteo archive snow")
for v in ["snow_depth", "snowfall", "snow_depth_water_equivalent"]:
    r = get("https://archive-api.open-meteo.com/v1/archive", params={"latitude": 46.03, "longitude": 7.45, "start_date": "2015-01-01",
            "end_date": "2015-01-10", "hourly": v, "models": "era5_land"})
    if r is not None:
        ok = r.ok and v in r.json().get("hourly", {})
        print(" ", v, r.status_code, "present" if ok else r.text[:200], (r.json().get("hourly_units") if r.ok else ""))
r = get("https://api.open-meteo.com/v1/forecast", params={"latitude": 46.03, "longitude": 7.45, "hourly": "snow_depth,snowfall,snow_depth_water_equivalent", "forecast_days": 10})
if r is not None: print("  forecast snow:", r.status_code, r.json().get("hourly_units") if r.ok else r.text[:300])
r = get("https://previous-runs-api.open-meteo.com/v1/forecast", params={"latitude": 46.03, "longitude": 7.45, "hourly": "snowfall,snowfall_previous_day1", "start_date": "2023-01-01", "end_date": "2023-01-05"})
if r is not None: print("  previous-runs snow:", r.status_code, r.json().get("hourly_units") if r.ok else r.text[:300])
r = get("https://flood-api.open-meteo.com/v1/flood", params={"latitude": 46.03, "longitude": 7.45, "daily": "river_discharge,river_discharge_mean", "ensemble": "true", "forecast_days": 30})
if r is not None: print("  flood ensemble:", r.status_code, list(r.json().get("daily", {}))[:8] if r.ok else r.text[:300])
