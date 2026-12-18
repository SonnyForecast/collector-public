#!/usr/bin/env python3
"""Probe national open-data NWP sources (18 Dec 2026, thread "Test a multi-weather TSFM ensemble for PV"):
MET Norway MEPS archive (thredds), DMI HARMONIE (STAC), GeoSphere Austria AROME (dataset API), FMI HARMONIE (WFS),
CHMI ALADIN (opendata.chmi.cz), IMGW (danepubliczne). Public log: names, counts, date ranges and status only,
never data values."""
import json
import re

import requests

UA = {"User-Agent": "collector-public/national-nwp-probe (research)"}
S = requests.Session()


def get(url, **kw):
    try:
        r = S.get(url, headers=UA, timeout=60, **kw)
        return r
    except requests.RequestException as e:
        print(f"  {url}: {type(e).__name__}")
        return None


def meps():
    base = "https://thredds.met.no/thredds/catalog/meps25epsarchive"
    for u in (f"{base}/catalog.html", f"{base}/catalog.xml", "https://thredds.met.no/thredds/catalog.html"):
        x = get(u)
        print(f"MEPS {u}: HTTP {x.status_code if x is not None else '-'}, {len(x.text) if x is not None else 0} bytes")
    r = get(f"{base}/catalog.html")
    years = sorted(set(re.findall(r"href='(\d{4})/catalog.html'|href=\"(\d{4})/catalog.html\"", r.text if r else "")))
    years = sorted({a or b for a, b in years})
    print(f"MEPS archive: HTTP {r.status_code if r else '-'}, years {years}")
    for day in ("2017/06/01", "2020/06/01", "2023/06/01", "2025/06/01"):
        r = get(f"{base}/{day}/catalog.html")
        names = re.findall(r"<tt>([^<]+)</tt>", r.text) if r is not None and r.ok else []
        sfc = [n for n in names if "sfc" in n or "det" in n or "extracted" in n]
        print(f"  {day}: HTTP {r.status_code if r else '-'}, {len(names)} entries; e.g. {sfc[:6] or names[:6]}")
        if r is not None and r.ok and day.startswith("2017"):
            sub = re.findall(r"href='([0-9]{2}/catalog.html)'", r.text)
            print(f"    sub-folders: {sub[:8]}")
    # variable names of one deterministic surface file (DDS = names and shapes, no values)
    for day, f in (("2025/06/01", "meps_det_sfc_20250601T00Z.ncml"), ("2020/06/01", "meps_det_2_5km_20200601T00Z.nc"),
                   ("2017/06/01", "meps_extracted_2_5km_20170601T00Z.nc")):
        r = get(f"https://thredds.met.no/thredds/dodsC/meps25epsarchive/{day}/{f}.dds")
        if r is not None and r.ok:
            v = re.findall(r"(\w+)\[", r.text)
            keep = [x for x in dict.fromkeys(v) if re.search(r"air_temp|wind|short|radiation|cloud|x_wind|integral", x)]
            print(f"  {f}: {len(set(v))} variables; radiation/temp/wind: {keep[:14]}")
        else:
            print(f"  {f}: HTTP {r.status_code if r is not None else '-'}")


def dmi():
    for base in ("https://opendataapi.dmi.dk/v1/forecastdata", "https://dmigw.govcloud.dk/v1/forecastdata"):
        r = get(f"{base}/collections")
        if r is None:
            continue
        print(f"DMI {base}: HTTP {r.status_code}")
        if r.ok:
            cols = [c.get("id") for c in r.json().get("collections", [])]
            print(f"  collections: {cols}")
            for c in [c for c in cols if "harmonie" in (c or "")][:2]:
                q = get(f"{base}/collections/{c}/items", params={"limit": 1, "sortorder": "modelRun,ASC"})
                q2 = get(f"{base}/collections/{c}/items", params={"limit": 1})
                for lab, x in (("first", q), ("any", q2)):
                    if x is not None and x.ok:
                        js = x.json()
                        ft = js.get("features", [{}])
                        p = ft[0].get("properties", {}) if ft else {}
                        print(f"  {c} {lab}: matched {js.get('numberMatched')}, modelRun {p.get('modelRun')}, "
                              f"file {ft[0].get('id') if ft else None}")
                    else:
                        print(f"  {c} {lab}: HTTP {x.status_code if x is not None else '-'}")
            for d in ("2026-12-01", "2026-11-01", "2026-06-01"):
                x = get(f"{base}/collections/harmonie_dini_sf/items",
                        params={"limit": 1, "modelRun": f"{d}T00:00:00Z"})
                n = len(x.json().get("features", [])) if x is not None and x.ok else None
                print(f"  harmonie_dini_sf run {d} 00Z: HTTP {x.status_code if x is not None else '-'}, items {n}")
            break


def geosphere():
    r = get("https://dataset.api.hub.geosphere.at/v1/datasets")
    print(f"GeoSphere: HTTP {r.status_code if r else '-'}")
    if r is None or not r.ok:
        return
    ids = [k for k in r.json() if "nwp" in k or "ensemble" in k or "forecast" in k]
    print(f"  forecast datasets: {ids}")
    for k in ids[:6]:
        m = get(f"https://dataset.api.hub.geosphere.at/v1{k.split('/v1')[-1] if '/v1' in k else k}/metadata")
        if m is not None and m.ok:
            js = m.json()
            par = [p.get("name") for p in js.get("parameters", [])]
            print(f"  {k}: keys {sorted(js)[:20]}")
            print(f"  {k}: start {js.get('start_time')}, end {js.get('end_time')}, freq {js.get('frequency')}, "
                  f"params {par[:20]}")
        else:
            print(f"  {k} metadata: HTTP {m.status_code if m is not None else '-'}")


def fmi():
    r = get("https://opendata.fmi.fi/wfs", params={"service": "WFS", "version": "2.0.0",
                                                   "request": "listStoredQueries"})
    qs = re.findall(r'id="([^"]+)"', r.text) if r is not None and r.ok else []
    print(f"FMI: HTTP {r.status_code if r else '-'}, {len(qs)} stored queries; "
          f"model ones: {[q for q in qs if re.search('harmonie|hirlam|grid|forecast', q, re.I)][:20]}")


def listing(name, url):
    r = get(url)
    hrefs = re.findall(r'href="([^"?]+)"', r.text) if r is not None and r.ok else []
    print(f"{name} {url}: HTTP {r.status_code if r is not None else '-'}, {len(hrefs)} links; e.g. {hrefs[:25]}")
    return hrefs


if __name__ == "__main__":
    for f in (meps, dmi, geosphere, fmi):
        try:
            f()
        except Exception as e:
            print(f"{f.__name__}: {type(e).__name__}")
    h = listing("CHMI", "https://opendata.chmi.cz/meteorology/weather/")
    for sub in [x for x in h if re.search("nwp|aladin|model", x, re.I)][:3]:
        listing("CHMI", "https://opendata.chmi.cz/meteorology/weather/" + sub.split("/weather/")[-1])
    for sub in ("CZ_1km/", "Lambert_2.3km/"):
        h2 = listing("CHMI", "https://opendata.chmi.cz/meteorology/weather/nwp_aladin/" + sub)
        if len(h2) > 1:
            listing("CHMI", "https://opendata.chmi.cz/meteorology/weather/nwp_aladin/" + sub + h2[1])
    listing("IMGW", "https://danepubliczne.imgw.pl/pl/datastore")
    listing("IPMA", "https://opendata.ipma.pt/")
