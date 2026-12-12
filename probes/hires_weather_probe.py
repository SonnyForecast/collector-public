#!/usr/bin/env python3
"""High-resolution morning weather runs for the CH 09:00 / 10:00 / 10:55 (Europe/Zurich) runs (7 Dec 2026, thread
"Add high-resolution morning weather runs"). Prints, for each source, WHEN each recent run was really published, and
what the Open-Meteo single-runs archive holds for each model. Public log: names, counts and times only, no values.

Sources (all open data):
  icon_d2   DWD ICON-D2 2.2 km, v1 layout on opendata.dwd.de (Last-Modified of the step that ends D+1)
  icon_ch2  MeteoSwiss ICON-CH2-EPS (OGD, STAC collection ch.meteoschweiz.ogd-forecasting-icon-ch2)
  arome     Meteo-France AROME 0.01 / 0.025 (data.gouv.fr dataset resources, created / last_modified)
  aifs      ECMWF AIFS single 0.25 (data.ecmwf.int Last-Modified of the step-48 index)
  om_runs   Open-Meteo single-runs API: model ids, first archived run, steps and variables with values

    python probes/hires_weather_probe.py [dwd|stac|arome|aifs|om_runs|all]
"""
import sys
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests

UA = {"User-Agent": "collector-public/hires-weather-probe (research)"}
NOW = datetime.now(timezone.utc).replace(microsecond=0)
TODAY = NOW.date()


def _lm(url):
    try:
        r = requests.head(url, headers=UA, timeout=30, allow_redirects=True)
        if r.status_code != 200:
            return f"HTTP {r.status_code}"
        lm = r.headers.get("Last-Modified")
        return pd.Timestamp(lm).tz_convert("UTC").strftime("%Y-%m-%d %H:%M") if lm else "no Last-Modified"
    except requests.RequestException as e:
        return type(e).__name__


def dwd():
    print("== DWD ICON-D2 (v1 layout): Last-Modified UTC of the step ending D+1 (and step 0)")
    base = "https://opendata.dwd.de/weather/nwp/v1/m/icon-d2/p/T_2M/r"
    for d in (TODAY - timedelta(days=1), TODAY):
        for hh in (0, 3, 6, 9):
            init = pd.Timestamp(datetime(d.year, d.month, d.day, hh, tzinfo=timezone.utc))
            end = (init.tz_convert("Europe/Zurich").normalize() + pd.Timedelta(days=2)).tz_convert("UTC")
            step = min(48, int((end - init) / pd.Timedelta(hours=1)))
            u = f"{base}/{init:%Y-%m-%dT%H}%3A00/s/PT{{:03d}}H00M.grib2"
            print(f"  {init:%Y-%m-%d %H}Z step 0: {_lm(u.format(0))} | step {step}: {_lm(u.format(step))}")


def stac():
    print("== MeteoSwiss ICON-CH2 / CH1 STAC")
    for coll in ("ch.meteoschweiz.ogd-forecasting-icon-ch2", "ch.meteoschweiz.ogd-forecasting-icon-ch1"):
        base = f"https://data.geo.admin.ch/api/stac/v1/collections/{coll}"
        try:
            c = requests.get(base, headers=UA, timeout=60).json()
            print(f"  {coll}: keys {sorted(c)[:12]}; extent {c.get('extent', {}).get('temporal')}")
            r = requests.get(f"{base}/items", params={"limit": 100}, headers=UA, timeout=60)
            j = r.json()
            feats = j.get("features", [])
            print(f"  items page: HTTP {r.status_code}, {len(feats)} features")
            rows = []
            for f in feats:
                p = f.get("properties", {})
                a = f.get("assets", {})
                rows.append(dict(id=f.get("id"), created=p.get("created"), updated=p.get("updated"),
                                 ref=p.get("forecast:reference_datetime"), var=p.get("forecast:variable"),
                                 hz=p.get("forecast:horizon"), pert=p.get("forecast:perturbed"), nassets=len(a)))
            if rows:
                d = pd.DataFrame(rows)
                print("  property keys:", sorted(feats[0].get("properties", {}))[:20])
                print("  sample ids:", list(d.id.head(3)))
                print("  asset names:", list(feats[0].get("assets", {}))[:3])
                print(d.drop(columns="id").head(8).to_string())
            # search by reference time for today's runs
            for hh in (0, 3, 6):
                ref = f"{TODAY:%Y-%m-%d}T{hh:02d}:00:00Z"
                body = {"collections": [coll], "forecast:reference_datetime": ref, "forecast:variable": "T_2M",
                        "forecast:perturbed": False, "limit": 200}
                s = requests.post("https://data.geo.admin.ch/api/stac/v1/search", json=body, headers=UA, timeout=60)
                fs = s.json().get("features", []) if s.ok else []
                cr = sorted(str(f["properties"].get("created")) for f in fs)
                hz = sorted(str(f["properties"].get("forecast:horizon")) for f in fs)
                print(f"  search {ref} T_2M control: HTTP {s.status_code}, {len(fs)} items; created "
                      f"{cr[0] if cr else '-'} .. {cr[-1] if cr else '-'}; horizons {hz[:2]}..{hz[-2:]}")
        except Exception as e:
            print(f"  {coll}: failed {type(e).__name__}: {str(e)[:120]}")


def arome():
    print("== Meteo-France AROME (data.gouv.fr)")
    for ds in ("paquets-arome-resolution-0-01deg", "paquets-arome-resolution-0-025deg"):
        try:
            j = requests.get(f"https://www.data.gouv.fr/api/1/datasets/{ds}/", headers=UA, timeout=60).json()
            res = j.get("resources", [])
            print(f"  {ds}: {len(res)} resources; licence {j.get('license')}")
            rows = [dict(title=r.get("title"), created=r.get("created_at"), modified=r.get("last_modified"),
                         size=r.get("filesize"), host=str(r.get("url", "")).split("/")[2] if r.get("url") else "")
                    for r in res]
            d = pd.DataFrame(rows)
            if len(d):
                print("  hosts:", d.host.value_counts().to_dict())
                d["run"] = d.title.str.extract(r"__(\d{4}-\d\d-\d\dT\d\d):00:00Z")[0]
                d["pkg"] = d.title.str.extract(r"__\d+__([A-Z0-9]+)__")[0]
                d["hh"] = d.title.str.extract(r"__(\d+H(?:\d+H)?)__")[0]
                print("  packages:", d.pkg.value_counts().to_dict())
                print("  sample titles:", list(d.title.head(3)))
                d["created"] = pd.to_datetime(d.created, utc=True, errors="coerce")
                g = d.groupby(["run", "pkg"]).agg(n=("title", "size"), first=("created", "min"),
                                                  last=("created", "max"), mb=("size", "mean"))
                g["mb"] = (g.mb / 1e6).round(1)
                print(g.tail(12).to_string())
                print("  hours of the newest run:", sorted(d[d.run == d.run.max()].hh.dropna().unique())[:60])
        except Exception as e:
            print(f"  {ds}: failed {type(e).__name__}: {str(e)[:120]}")


def aifs():
    print("== ECMWF open data (data.ecmwf.int) Last-Modified UTC")
    for d in (TODAY - timedelta(days=2), TODAY - timedelta(days=1), TODAY):
        for hh in ("00", "06"):
            ds = d.strftime("%Y%m%d")
            for path, typ in (("aifs-single/0p25/oper", "oper-fc"), ("ifs/0p25/oper", "oper-fc"),
                              ("ifs/0p25/scda", "scda-fc")):
                if path.endswith("scda") and hh == "00":
                    continue
                u = f"https://data.ecmwf.int/forecasts/{ds}/{hh}z/{path}/{ds}{hh}0000-48h-{typ}.index"
                print(f"  {ds} {hh}z {path}: {_lm(u)}")


OM = "https://single-runs-api.open-meteo.com/v1/forecast"
OM_MODELS = ["icon_d2", "dwd_icon_d2", "meteoswiss_icon_ch2", "meteoswiss_icon_ch1", "meteofrance_arome_france_hd",
             "meteofrance_arome_france", "ecmwf_aifs025_single", "ecmwf_aifs025", "icon_eu"]
OM_VARS = ["temperature_2m", "wind_speed_10m", "wind_speed_100m", "wind_speed_80m", "wind_speed_120m",
           "shortwave_radiation", "direct_radiation", "diffuse_radiation", "cloud_cover"]


def om_runs():
    print("== Open-Meteo single-runs archive (point Zurich 47.4/8.5): non-null counts per variable")
    runs = ["2026-04-01T06:00", "2026-04-02T06:00", "2026-04-03T00:00", "2026-06-15T06:00", "2026-11-01T06:00",
            (pd.Timestamp(TODAY) - pd.Timedelta(days=2)).strftime("%Y-%m-%dT06:00"),
            (pd.Timestamp(TODAY) - pd.Timedelta(days=2)).strftime("%Y-%m-%dT03:00")]
    for m in OM_MODELS:
        for run in runs:
            try:
                r = requests.get(OM, params=dict(latitude=47.4, longitude=8.5, hourly=",".join(OM_VARS), models=m,
                                                 run=run, timezone="GMT", forecast_hours=72), headers=UA, timeout=90)
                if not r.ok:
                    print(f"  {m} {run}: HTTP {r.status_code} {r.json().get('reason', '')[:90] if 'json' in r.headers.get('content-type', '') else ''}")
                    continue
                h = pd.DataFrame(r.json().get("hourly", {}))
                nn = {v: int(h[v].notna().sum()) for v in OM_VARS if v in h}
                last = h.time[h.temperature_2m.notna()].max() if "temperature_2m" in h else "-"
                print(f"  {m} {run}: {len(h)} rows, last time with temp {last}; non-null {nn}")
            except Exception as e:
                print(f"  {m} {run}: failed {type(e).__name__}: {str(e)[:100]}")


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    print(f"probe at {NOW:%Y-%m-%d %H:%M} UTC")
    for name, fn in (("dwd", dwd), ("stac", stac), ("arome", arome), ("aifs", aifs), ("om_runs", om_runs)):
        if what in (name, "all"):
            fn()


def detail():
    """Collection assets / parameters of ICON-CH2, one control GRIB's grid, and the fields in AROME SP1-SP3."""
    import eccodes
    base = "https://data.geo.admin.ch/api/stac/v1/collections/ch.meteoschweiz.ogd-forecasting-icon-ch2"
    c = requests.get(base, headers=UA, timeout=60).json()
    print("== ICON-CH2 licence:", c.get("license"), "| collection assets:", {k: v.get("href", "").split("/")[-1]
                                                                            for k, v in c.get("assets", {}).items()})
    want = []
    ref = f"{TODAY:%Y-%m-%d}T00:00:00Z"
    for v in want:
        body = {"collections": ["ch.meteoschweiz.ogd-forecasting-icon-ch2"], "forecast:reference_datetime": ref,
                "forecast:variable": v, "forecast:perturbed": False, "forecast:horizon": "P1DT00H00M00S", "limit": 5}
        s = requests.post("https://data.geo.admin.ch/api/stac/v1/search", json=body, headers=UA, timeout=60)
        fs = s.json().get("features", []) if s.ok else []
        print(f"  {v}: {len(fs)} items at +24 h")
        if fs and v in ("T_2M", "ASWDIR_S", "U_10M"):
            a = list(fs[0]["assets"].values())[0]
            raw = requests.get(a["href"], headers=UA, timeout=120).content
            h = eccodes.codes_new_from_message(raw)
            ks = {}
            for k in ("gridType", "shortName", "units", "numberOfDataPoints", "typeOfLevel", "stepType",
                      "number", "perturbationNumber"):
                try:
                    ks[k] = eccodes.codes_get(h, k)
                except Exception:
                    ks[k] = None
            eccodes.codes_release(h)
            print(f"    {len(raw) / 1e6:.1f} MB, first message {ks}")
    print("== AROME packages (one hour of today's 06Z run)")
    for res, pkg, hh in (("001", "SP2", "24H"), ("001", "SP3", "24H"),
                         ("0025", "SP1", "19H24H"), ("0025", "SP2", "19H24H"), ("0025", "SP3", "19H24H")):
        iso = f"{TODAY:%Y-%m-%d}T06:00:00Z"
        u = f"https://meteofrance-pnt.s3.rbx.io.cloud.ovh.net/pnt/{iso}/arome/{res}/{pkg}/arome__{res}__{pkg}__{hh}__{iso}.grib2"
        r = requests.get(u, headers=UA, timeout=300)
        if not r.ok:
            print(f"  {res} {pkg}: HTTP {r.status_code}"); continue
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".grib2") as f:
            f.write(r.content); f.flush()
            names = []
            with open(f.name, "rb") as fh:
                while True:
                    h = eccodes.codes_grib_new_from_file(fh)
                    if h is None:
                        break
                    def gk(k):
                        try:
                            return eccodes.codes_get(h, k)
                        except Exception:
                            return "?"
                    names.append(f"{gk('shortName')}/{gk('typeOfLevel')}{gk('level')}/{gk('stepType')}/"
                                 f"{gk('parameterCategory')}.{gk('parameterNumber')}/{gk('units')}")
                    g = eccodes.codes_get(h, "gridType")
                    eccodes.codes_release(h)
        print(f"  {res} {pkg}: {len(r.content) / 1e6:.0f} MB, grid {g}, {len(names)} messages: "
              f"{sorted(set(names))[:40]}")
    print("Last-Modified of AROME 0.01 SP1 hour 41 of today's 00/03/06Z runs:")
    for hh in (0, 3, 6):
        iso = f"{TODAY:%Y-%m-%d}T{hh:02d}:00:00Z"
        for res, name in (("001", f"arome__001__SP1__41H__{iso}"), ("0025", f"arome__0025__SP1__37H42H__{iso}")):
            print(f"  {iso} {res}: {_lm(f'https://meteofrance-pnt.s3.rbx.io.cloud.ovh.net/pnt/{iso}/arome/{res}/SP1/{name}.grib2')}")


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "detail":
    detail()


def ch1():
    """ICON-CH1-EPS sizes (12 Dec 2026): items per run (control / perturbed), horizon, bytes per field, grid size.
    Prints counts and sizes only."""
    import eccodes
    S = requests.Session()
    coll = "ch.meteoschweiz.ogd-forecasting-icon-ch1"
    url = "https://data.geo.admin.ch/api/stac/v1/search"
    now = datetime.now(timezone.utc)
    for back in (6, 9):
        init = (now - timedelta(hours=back)).replace(minute=0, second=0, microsecond=0)
        init = init.replace(hour=init.hour // 3 * 3)
        ref = init.strftime("%Y-%m-%dT%H:00:00Z")
        for pert in (False, True):
            body = {"collections": [coll], "forecast:reference_datetime": ref, "forecast:variable": "T_2M",
                    "forecast:perturbed": pert, "limit": 100}
            hz, sizes, cols, u, b = [], [], set(), url, body
            for _ in range(10):
                r = S.post(u, json=b, timeout=60)
                if not r.ok:
                    print(ref, pert, "search status", r.status_code); break
                j = r.json()
                for ft in j.get("features", []):
                    cols.add(ft.get("collection"))
                    hz.append(ft["properties"].get("forecast:horizon"))
                    a = list(ft["assets"].values())[0]
                    sizes.append((a.get("file:size"), a["href"]))
                nx = [ln for ln in j.get("links", []) if ln.get("rel") == "next"]
                if not nx:
                    break
                u, b = nx[0]["href"], nx[0].get("body", b)
            print(f"{ref} perturbed={pert}: {len(hz)} items, collections {sorted(c for c in cols if c)}, "
                  f"horizons {sorted(hz)[:1]}..{sorted(hz)[-1:]}")
            if sizes:
                href = sizes[len(sizes) // 2][1]
                raw = S.get(href, timeout=120).content
                h = eccodes.codes_new_from_message(raw[:])
                n = eccodes.codes_get_size(h, "values")
                nmsg = raw.count(b"GRIB")
                print(f"  one item: {len(raw) / 1e6:.2f} MB, {nmsg} GRIB messages, {n} values per message, "
                      f"listed size {sizes[len(sizes) // 2][0]}")
                eccodes.codes_release(h)


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "ch1":
    ch1()
