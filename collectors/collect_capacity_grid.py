#!/usr/bin/env python3
"""Installed wind / PV capacity on the ECMWF ENS 0.25° grid, by country and year (capacity weights for the weather
areas, 2 Dec 2026).

Why: the ENS collector stores area averages with uniform weights inside each country mask. Wind and PV fleets are
not uniform (PV sits mostly in southern Germany, wind in the north), so the weather that matters for output is the
capacity-weighted average. This collector builds the weights; collect_ecmwf_ens_history.py --set cap uses them.

Sources (open data; attribution in HPFC-data `data/weather_fc/capacity_grid/meta.json`):
  DE  Marktstammdatenregister (Bundesnetzagentur, dl-de/by-2-0) via open-mastr bulk export, wind + solar units:
      unit coordinates where given, else the centroid of the unit's postcode (GeoNames postal codes, CC BY 4.0)
  FR  ODRÉ "Registre national des installations de production et de stockage d'électricité (agrégé)" (Licence
      Ouverte / Etalab 2.0), wind + solar, located at the commune centroid (geo.api.gouv.fr, Etalab 2.0)
  CH  BFE "Elektrizitätsproduktionsanlagen" (opendata.swiss / geo.admin.ch, open use with source), PV + wind,
      LV95 coordinates
IT and AT keep the uniform masks for now (no open unit-level register with locations found).
Basis of the totals (checked 28 Dec 2026): DE sums MaStR Nettonennleistung (net, inverter-limited AC), so DE PV is about
10-12 % below official totals, which count module power (Energy-Charts "Solar AC" is the comparable figure). CH holds only
the plants in the BFE list (registered with Pronovo); its PV total has been about 10 % below the official statistics
(Swissolar / SFOE, module power) since 2023, most likely small unregistered plants. Use the grid as weights; do not read
its totals as national capacity.

Output (HPFC-data, private): data/weather_fc/capacity_grid/
  capacity_grid.csv.gz   country, tech (wind | pv), year, lat, lon, mw — capacity in operation on 1 Jan of `year`
                         (2020 .. next year), summed per 0.25° cell (cell centres on the ENS grid); units without a
                         commissioning date count in every year; decommissioned units leave in their year
  meta.json              build date, sources, unit counts and MW per country / tech / year, located share

  python collect_capacity_grid.py inspect   # reachability, columns and row counts only (logs are public)
  python collect_capacity_grid.py build
  python collect_capacity_grid.py build --by-registration   # (28 Dec 2026) DE units count from the later of
        commissioning and MaStR registration (Registrierungsdatum), so a unit registered late enters the year it
        was registered; units commissioned before the MaStR start (31 Jan 2019) keep their commissioning date (they
        were in the earlier registers). Without the option the output is unchanged.
  python collect_capacity_grid.py build --archive   # also keep this build as capacity_grid/archive/<yyyy-mm>.csv.gz
        (~0.14 MB a month): FR and CH registers carry no registration date, so the monthly builds are the only
        record of what was known when
Raw downloads stay on the runner. Logs print counts and shares only, never values per location.
"""
import argparse
import io
import json
import os
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import requests

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "weather_fc" / "capacity_grid"
WORK = Path(os.environ.get("CAP_WORK", "/tmp/capgrid"))
UA = {"User-Agent": "collector-public capacity grid (research)"}
YEARS = list(range(2020, pd.Timestamp.utcnow().year + 2))
RES = 0.25
BY_REG = False                      # --by-registration
ARCHIVE = False                     # --archive
MASTR_START = pd.Timestamp("2019-01-31")

GEONAMES_DE = "https://download.geonames.org/export/zip/DE.zip"
ODRE = ("https://odre.opendatasoft.com/api/explore/v2.1/catalog/datasets/"
        "registre-national-installation-production-stockage-electricite-agrege/exports/csv")
COMMUNES = "https://geo.api.gouv.fr/communes?fields=code,centre&format=json&geometry=centre"
BFE = ("https://data.geo.admin.ch/ch.bfe.elektrizitaetsproduktionsanlagen/csv/2056/"
       "ch.bfe.elektrizitaetsproduktionsanlagen.zip")


def get(url, **kw):
    for i in range(4):
        try:
            r = requests.get(url, headers=UA, timeout=600, **kw)
            r.raise_for_status()
            return r
        except Exception as e:
            print(f"GET attempt {i + 1} failed ({type(e).__name__})", flush=True)
            if i == 3:
                raise
            import time
            time.sleep(30 * (i + 1))


def pick(cols, *cands):
    """first column name in cols matching one of the candidates (case-insensitive)"""
    low = {c.lower(): c for c in cols}
    for c in cands:
        if c.lower() in low:
            return low[c.lower()]
    return None


def stock_by_year(df):
    """df: lat, lon, mw, start (Timestamp or NaT), end (Timestamp or NaT) -> long (year, lat, lon, mw) on the grid"""
    df = df.dropna(subset=["lat", "lon", "mw"])
    df = df[df.mw > 0].copy()
    df["lat"] = (df.lat / RES).round() * RES
    df["lon"] = (df.lon / RES).round() * RES
    out = []
    for y in YEARS:
        t = pd.Timestamp(f"{y}-01-01")
        on = (df.start.isna() | (df.start < t)) & (df.end.isna() | (df.end >= t))
        g = df[on].groupby(["lat", "lon"]).mw.sum().reset_index()
        g.insert(0, "year", y)
        out.append(g)
    return pd.concat(out)


# ------------------------------------------------------------------ DE: MaStR
def plz_centroids():
    z = zipfile.ZipFile(io.BytesIO(get(GEONAMES_DE).content))
    g = pd.read_csv(z.open("DE.txt"), sep="\t", header=None, dtype={1: str},
                    usecols=[1, 9, 10], names=["plz", "lat", "lon"])
    return g.groupby("plz")[["lat", "lon"]].mean()


def mastr_units(tech):
    from open_mastr import Mastr
    import time
    db = Mastr()
    data = {"wind": "wind", "pv": "solar"}[tech]
    for i in range(4):
        try:
            db.download(method="bulk", data=[data])
            break
        except Exception as e:
            print(f"MaStR download attempt {i + 1} failed: {type(e).__name__}", flush=True)
            if i == 3:
                raise
            time.sleep(120 * (i + 1))
    table = f"{data}_extended"
    cols = pd.read_sql(f"SELECT * FROM {table} LIMIT 1", db.engine).columns.tolist()
    want = ["Nettonennleistung", "Inbetriebnahmedatum", "DatumEndgueltigeStilllegung", "EinheitBetriebsstatus",
            "Laengengrad", "Breitengrad", "Postleitzahl", "Land", "Lage", "Registrierungsdatum"]
    use = [c for c in want if c in cols]
    print(f"MaStR {table}: columns used {use}; missing {[c for c in want if c not in cols]}", flush=True)
    return pd.read_sql(f"SELECT {', '.join(use)} FROM {table}", db.engine)


def de(tech, plz):
    u = mastr_units(tech)
    n0 = len(u)
    if "Land" in u:
        u = u[u.Land.isna() | (u.Land.astype(str).str.contains("Deutschland"))]
    st = u.get("EinheitBetriebsstatus", pd.Series("", index=u.index)).astype(str)
    u = u[~st.str.contains("Planung")]                               # planned units never ran
    lat = pd.to_numeric(u.get("Breitengrad"), errors="coerce")
    lon = pd.to_numeric(u.get("Laengengrad"), errors="coerce")
    ok = lat.between(46, 56) & lon.between(5, 16)
    code = u.Postleitzahl.astype(str).str.extract(r"(\d{5})")[0]
    lat = lat.where(ok, code.map(plz.lat)); lon = lon.where(ok, code.map(plz.lon))
    if tech == "wind" and "Lage" in u:                               # offshore units without coordinates: no PLZ
        off = u.Lage.astype(str).str.contains("See") & lat.isna()
        print(f"DE wind offshore units without coordinates: {int(off.sum())}", flush=True)
    start = pd.to_datetime(u.Inbetriebnahmedatum, errors="coerce")
    if BY_REG and "Registrierungsdatum" in u:
        reg = pd.to_datetime(u.Registrierungsdatum, errors="coerce")
        late = (start >= MASTR_START) & (reg > start)
        print(f"DE {tech}: {int(late.sum())} units counted from their registration date "
              f"({round(float(pd.to_numeric(u.Nettonennleistung, errors='coerce')[late].sum() / 1000), 1)} MW)", flush=True)
        start = start.where(~late, reg)
    df = pd.DataFrame({"lat": lat, "lon": lon, "mw": pd.to_numeric(u.Nettonennleistung, errors="coerce") / 1000,
                       "start": start,
                       "end": pd.to_datetime(u.get("DatumEndgueltigeStilllegung"), errors="coerce")})
    stats = dict(units=int(n0), units_used=int(len(u)), mw_total=round(float(df.mw.sum()), 1),
                 located_coord_share=round(float(ok.mean()), 3),
                 located_mw_share=round(float(df.mw[df.lat.notna()].sum() / df.mw.sum()), 4))
    print(f"DE {tech}: {stats}", flush=True)
    return stock_by_year(df), stats


# ------------------------------------------------------------------ FR: ODRÉ register (aggregated)
def fr_register():
    f = WORK / "odre.csv"
    if not f.exists():
        WORK.mkdir(parents=True, exist_ok=True)
        f.write_bytes(get(ODRE, params={"delimiter": ";"}).content)
    return pd.read_csv(f, sep=";", low_memory=False)


def fr(tech, reg, communes):
    c_fil = pick(reg.columns, "filiere", "codefiliere")
    c_com = pick(reg.columns, "codeinseecommune", "codeinsee", "code_insee_commune")
    c_mw = pick(reg.columns, "puismaxinstallee", "puismaxinstallée", "puissance_max_installee")
    c_dt = pick(reg.columns, "datemiseenservice", "date_mise_en_service")
    c_dd = pick(reg.columns, "datedeconnexion", "date_deraccordement")
    fil = reg[c_fil].astype(str).str.lower()
    r = reg[fil.str.contains("eolien" if tech == "wind" else "solaire")]
    c_imp = pick(reg.columns, "codeinseecommuneimplantation")
    code = r[c_com].astype(str).str.replace(r"\.0$", "", regex=True).str.zfill(5)
    if c_imp:                                                        # where the plant stands, when given
        imp = r[c_imp].astype(str).str.replace(r"\.0$", "", regex=True).str.zfill(5)
        code = imp.where(imp.isin(communes.index), code)
    lat, lon = code.map(communes.lat), code.map(communes.lon)
    c_dep = pick(reg.columns, "codedepartement")                     # fallback: centre of the département's communes
    if c_dep:
        dep = communes.groupby(communes.index.str[:2])[["lat", "lon"]].mean()
        dc = r[c_dep].astype(str).str.replace(r"\.0$", "", regex=True).str.zfill(2).str[:2]
        lat, lon = lat.fillna(dc.map(dep.lat)), lon.fillna(dc.map(dep.lon))
    mw = pd.to_numeric(r[c_mw], errors="coerce") / 1000                 # kW -> MW
    df = pd.DataFrame({"lat": lat, "lon": lon, "mw": mw,
                       "start": pd.to_datetime(r[c_dt], errors="coerce", format="mixed", dayfirst=True) if c_dt else pd.NaT,
                       "end": pd.to_datetime(r[c_dd], errors="coerce", format="mixed", dayfirst=True) if c_dd else pd.NaT})
    stats = dict(rows=int(len(r)), mw_total=round(float(mw.sum()), 1),
                 commune_mw_share=round(float(mw[code.isin(communes.index)].sum() / mw.sum()), 4),
                 located_mw_share=round(float(mw[lat.notna()].sum() / mw.sum()), 4),
                 dated_mw_share=round(float(mw[df.start.notna()].sum() / mw.sum()), 4))
    print(f"FR {tech}: {stats}", flush=True)
    return stock_by_year(df), stats


def fr_communes():
    js = get(COMMUNES).json()
    rows = [(c["code"], c["centre"]["coordinates"][1], c["centre"]["coordinates"][0]) for c in js if c.get("centre")]
    return pd.DataFrame(rows, columns=["code", "lat", "lon"]).set_index("code")


# ------------------------------------------------------------------ CH: BFE plant list
def lv95_to_wgs84(e, n):
    """swisstopo approximate formulas (accuracy ~1 m)"""
    y = (e - 2600000) / 1e6
    x = (n - 1200000) / 1e6
    lon = 2.6779094 + 4.728982 * y + 0.791484 * y * x + 0.1306 * y * x * x - 0.0436 * y ** 3
    lat = 16.9023892 + 3.238272 * x - 0.270978 * y * y - 0.002528 * x * x - 0.0447 * y * y * x - 0.0140 * x ** 3
    return lat * 100 / 36, lon * 100 / 36


def ch_plants():
    z = zipfile.ZipFile(io.BytesIO(get(BFE).content))
    name = next(n for n in z.namelist() if n.lower().endswith("electricityproductionplant.csv"))
    return pd.read_csv(z.open(name), low_memory=False)


def ch(tech, p):
    c_sub = pick(p.columns, "SubCategory")
    sub = {"pv": "subcat_2", "wind": "subcat_3"}[tech]
    r = p[p[c_sub].astype(str) == sub]
    lat, lon = lv95_to_wgs84(pd.to_numeric(r["_x"], errors="coerce"), pd.to_numeric(r["_y"], errors="coerce"))
    mw = pd.to_numeric(r[pick(p.columns, "TotalPower")], errors="coerce") / 1000
    df = pd.DataFrame({"lat": lat, "lon": lon, "mw": mw,
                       "start": pd.to_datetime(r[pick(p.columns, "BeginningOfOperation")], errors="coerce"),
                       "end": pd.NaT})
    stats = dict(rows=int(len(r)), mw_total=round(float(mw.sum()), 1),
                 located_mw_share=round(float(mw[df.lat.notna()].sum() / mw.sum()), 4))
    print(f"CH {tech}: {stats}", flush=True)
    return stock_by_year(df), stats


# ------------------------------------------------------------------ main
def inspect():
    for name, url, kw in (("geonames DE", GEONAMES_DE, {}), ("BFE plants", BFE, {}),
                          ("geo.api.gouv.fr communes", COMMUNES, {}),
                          ("ODRÉ register (first rows)", ODRE, {"params": {"delimiter": ";", "limit": 5}})):
        try:
            r = get(url, **kw)
            print(f"{name}: HTTP {r.status_code}, {len(r.content)} bytes", flush=True)
            if "ODR" in name:
                print("  columns:", list(pd.read_csv(io.BytesIO(r.content), sep=";").columns), flush=True)
            if "BFE" in name:
                z = zipfile.ZipFile(io.BytesIO(r.content))
                print("  files:", z.namelist(), flush=True)
                n = next(n for n in z.namelist() if n.lower().endswith("electricityproductionplant.csv"))
                d = pd.read_csv(z.open(n), low_memory=False)
                print("  columns:", list(d.columns), "rows", len(d), flush=True)
                print("  SubCategory counts:", d["SubCategory"].value_counts().to_dict(), flush=True)
        except Exception as e:
            print(f"{name}: FAILED {type(e).__name__}", flush=True)


def build():
    parts, meta = [], {"built_utc": pd.Timestamp.utcnow().strftime("%Y-%m-%d %H:%M"), "res_deg": RES,
                       "sources": {"DE": "Marktstammdatenregister - (c) Bundesnetzagentur, dl-de/by-2-0; "
                                         "postcode centroids GeoNames (CC BY 4.0)",
                                   "FR": "ODRÉ registre national des installations (agrégé), Licence Ouverte 2.0; "
                                         "commune centres geo.api.gouv.fr (Etalab 2.0)",
                                   "CH": "BFE Elektrizitätsproduktionsanlagen (opendata.swiss / geo.admin.ch)"},
                       "stats": {}, "de_start": "max(commissioning, registration) for units commissioned from "
                                                  "31 Jan 2019" if BY_REG else "commissioning"}
    jobs = []
    try:
        plz = plz_centroids()
        jobs += [("DE", t, (lambda t=t: de(t, plz))) for t in ("wind", "pv")]
    except Exception as e:
        print(f"DE skipped: {type(e).__name__}", flush=True)
    try:
        reg, com = fr_register(), fr_communes()
        jobs += [("FR", t, (lambda t=t: fr(t, reg, com))) for t in ("wind", "pv")]
    except Exception as e:
        print(f"FR skipped: {type(e).__name__}", flush=True)
    try:
        pl = ch_plants()
        jobs += [("CH", t, (lambda t=t: ch(t, pl))) for t in ("wind", "pv")]
    except Exception as e:
        print(f"CH skipped: {type(e).__name__}", flush=True)
    fail = 0
    for c, t, fn in jobs:
        try:
            g, st = fn()
        except Exception as e:
            print(f"{c} {t} FAILED: {type(e).__name__}: {str(e)[:120]}", flush=True); fail = 1; continue
        g.insert(0, "tech", t); g.insert(0, "country", c)
        parts.append(g)
        st["mw_by_year"] = {int(y): round(float(v), 1) for y, v in g.groupby("year").mw.sum().items()}
        st["cells"] = int(g[g.year == g.year.max()].shape[0])
        meta["stats"][f"{c}_{t}"] = st
    if not parts:
        print("::error::no capacity grid built"); sys.exit(1)
    out = pd.concat(parts)
    out["mw"] = out.mw.round(3)
    OUT.mkdir(parents=True, exist_ok=True)
    out.to_csv(OUT / "capacity_grid.csv.gz", index=False, compression={"method": "gzip", "mtime": 0})
    (OUT / "meta.json").write_text(json.dumps(meta, indent=1))
    if ARCHIVE:
        (OUT / "archive").mkdir(exist_ok=True)
        out.to_csv(OUT / "archive" / f"{pd.Timestamp.utcnow():%Y-%m}.csv.gz", index=False,
                   compression={"method": "gzip", "mtime": 0})
    print("written:", {k: (v["cells"], v["mw_by_year"].get(max(YEARS) - 1)) for k, v in meta["stats"].items()})
    sys.exit(fail)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["inspect", "build"])
    ap.add_argument("--by-registration", action="store_true")
    ap.add_argument("--archive", action="store_true")
    a = ap.parse_args()
    BY_REG, ARCHIVE = a.by_registration, a.archive
    inspect() if a.mode == "inspect" else build()
