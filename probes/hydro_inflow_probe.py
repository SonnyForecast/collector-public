#!/usr/bin/env python3
"""Probe free Swiss inflow / snow sources (5 Dec 2026, hydro-inflow thread), round 2: structures only.
Logs: status codes, field names, counts and date ranges only (no data values)."""
import io, json, re
import requests
import pandas as pd

S = requests.Session(); S.headers["User-Agent"] = "collector-public probe"
def get(u, **k):
    try: return S.get(u, timeout=90, **k)
    except Exception as e: print("  ERR", type(e).__name__); return None
def shape(o, d=0, maxd=4):
    if d > maxd: return "…"
    if isinstance(o, dict): return {k: shape(v, d + 1) for k, v in list(o.items())[:25]}
    if isinstance(o, list): return [f"list[{len(o)}]", shape(o[0], d + 1)] if o else "list[0]"
    return type(o).__name__

print("===== hydrodaten forecast stations")
r = get("https://www.hydrodaten.admin.ch/de/messstationen-vorhersage")
if r is not None and r.ok:
    nos = sorted(set(re.findall(r'stationen-und-daten/(\d{4})', r.text)))
    print("  forecast page station links:", len(nos), nos)
    print("  json/csv links:", sorted(set(re.findall(r'"([^"]*\.(?:json|csv|geojson)[^"]*)"', r.text)))[:30])
for u in ["https://www.hydrodaten.admin.ch/plots/q_forecast/2009_q_forecast_de.json",
          "https://www.hydrodaten.admin.ch/plots/p_forecast/2009_p_forecast_de.json"]:
    r = get(u)
    if r is not None and r.ok:
        j = r.json(); print(" ", u.split("/")[-1], json.dumps(shape(j))[:1500])
        for tr in j["plot"].get("data", [])[:20]:
            x = tr.get("x") or []
            print("   trace name=%r type=%s n=%d x0=%s x1=%s" % (tr.get("name"), tr.get("type"), len(x), x[0] if x else None, x[-1] if x else None))
        lay = j["plot"].get("layout", {})
        print("   layout title:", json.dumps(lay.get("title"))[:200], "annotations:", [a.get("text") for a in lay.get("annotations", [])][:8])
r = get("https://www.bafu.admin.ch/dam/en/sd-web/5NAitqNKub6m/allgemeine_bedingungenfuerdasherunterladenaktuellerhydrologische.pdf")
print("  terms pdf:", None if r is None else (r.status_code, len(r.content)))

print("===== SLF openapi")
r = get("https://measurement-api.slf.ch/openapi.json")
if r is not None and r.ok:
    j = r.json(); print("  info:", json.dumps(j.get("info"))[:800])
    for p, v in j["paths"].items():
        for m, o in v.items():
            print("  ", m.upper(), p, [(q["name"], q.get("schema", {}).get("type")) for q in o.get("parameters", [])], (o.get("description") or o.get("summary") or "")[:200])
    for k, sch in j.get("components", {}).get("schemas", {}).items():
        print("  schema", k, list(sch.get("properties", {}))[:40])
r = get("https://measurement-api.slf.ch/public/api/study-plot/measurements")
if r is not None and r.ok:
    x = pd.DataFrame(r.json()); print("  study-plot rows", len(x), "cols", list(x.columns), "dates", x.iloc[:, 1].min(), x.iloc[:, 1].max(), "stations", x.iloc[:, 0].nunique())
r = get("https://measurement-api.slf.ch/public/api/imis/measurements")
if r is not None and r.ok:
    x = pd.DataFrame(r.json()); print("  imis rows", len(x), "cols", list(x.columns), "dates", x.measure_date.min(), x.measure_date.max(), "stations", x.station_code.nunique())
r = get("https://measurement-api.slf.ch/public/api/imis/station/WFJ2/measurements", params={"from": "2025-12-01T00:00:00Z", "to": "2025-12-03T00:00:00Z"})
if r is not None: print("  imis WFJ2 from/to:", r.status_code, len(r.json()) if r.ok else r.text[:200])
r = get("https://www.envidat.ch/api/action/package_show", params={"id": "imis-measuring-network"})
if r is not None and r.ok:
    res = r.json()["result"]; print("  envidat licence:", res.get("license_id"), res.get("license_title"))
    for rs in res.get("resources", []): print("   res", rs.get("name"), rs.get("url"), rs.get("format"))
    m = re.search(r"(?is)terms of use.{0,600}", res.get("notes", "")); print("   notes:", m.group(0)[:600] if m else res.get("notes", "")[:600])

print("===== MeteoSwiss smn snow params + one daily file")
r = get("https://data.geo.admin.ch/ch.meteoschweiz.ogd-smn/ogd-smn_meta_parameters.csv")
p = pd.read_csv(io.BytesIO(r.content), sep=";", encoding="latin-1")
m = p.parameter_description_en.astype(str).str.contains("snow", case=False) | p.parameter_shortname.str.startswith(("hto", "hns", "rre150d", "tre200d"))
print(p.loc[m, ["parameter_shortname", "parameter_description_en", "parameter_unit"] if "parameter_unit" in p else ["parameter_shortname", "parameter_description_en"]].to_string())
for u in ["https://data.geo.admin.ch/ch.meteoschweiz.ogd-smn/wfj/ogd-smn_wfj_d_historical.csv",
          "https://data.geo.admin.ch/ch.meteoschweiz.ogd-smn/wfj/ogd-smn_wfj_d_recent.csv",
          "https://data.geo.admin.ch/ch.meteoschweiz.ogd-nime/abo/ogd-nime_abo_d_historical.csv",
          "https://data.geo.admin.ch/ch.meteoschweiz.ogd-nime/abo/ogd-nime_abo_d_recent.csv"]:
    r = get(u)
    if r is not None and r.ok:
        x = pd.read_csv(io.BytesIO(r.content), sep=";", encoding="latin-1")
        print(" ", u.split("/")[-1], "rows", len(x), "cols", list(x.columns)[:12], "...", len(x.columns), "t", x.iloc[0, 1], "..", x.iloc[-1, 1],
              "last-modified", r.headers.get("last-modified"))
    else: print(" ", u, None if r is None else r.status_code)
