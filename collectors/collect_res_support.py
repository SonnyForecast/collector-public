#!/usr/bin/env python3
"""Renewable fleets by support-scheme attributes and vintage, from open plant registers (thread "Map renewable
subsidy schemes by country", 4 Dec 2026).

Why: how deep the summer midday price dip goes depends on which plants keep producing at negative prices, and that
is set by each plant's support scheme (feed-in tariff, market premium with or without the negative-price rule,
merchant / PPA, self-consumption rooftop PV), which in turn depends on its commissioning date, size and the rules of
its vintage. This collector counts the fleets bottom-up from the registers; the scheme rules and bid floors are
applied downstream (spot-ensemble, claude/res-subsidy-findings.md).

Sources (open data; attribution in meta.json):
  DE  Marktstammdatenregister (Bundesnetzagentur, dl-de/by-2-0) via open-mastr bulk export: solar, wind, biomass,
      hydro, storage units (+ EEG tables for the EEG commissioning date and tender award)
  FR  ODRÉ / data.gouv "Registre national des installations de production et de stockage d'électricité" (Licence
      Ouverte 2.0): current register (ODRÉ API) and the yearly snapshots 31/12/2019 .. 31/12/2025 (data.gouv)
  NL  RVO "SDE-projecten in beheer" (all SDE / SDE+ / SDE++ projects with round, category, capacity)
  CH  BFE "Elektrizitätsproduktionsanlagen" (opendata.swiss / geo.admin.ch, open use with source)

Output (HPFC-data, private): data/res_support/
  de_mastr_stock.csv.gz   asof, tech, lage, feed, size, comm_year, dv, tender, mw, units   (asof = year end
                          2015..last year, plus the current month end; stock in operation by commissioning date)
  fr_register.csv.gz      snapshot, filiere, technologie, size, comm_year, mw, units
  nl_sde.csv.gz           round, category, realised, setup, in_use_year, term_y, mw (empty: the list has no
                          capacity), max_subsidy_eur, projects
  ch_bfe.csv.gz           asof, subcategory, plantcategory, size, comm_year, mw, units
  meta_<parts>.json       build time, sources, columns found, value counts of scheme-like columns, totals

  python collect_res_support.py inspect      # reachability, columns and row counts only (logs are public)
  python collect_res_support.py build [de fr nl ch]
Raw downloads stay on the runner. Logs print counts and totals only.
"""
import io
import json
import os
import re
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import requests

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "res_support"
WORK = Path(os.environ.get("RES_WORK", "/tmp/res_support"))
UA = {"User-Agent": "collector-public res-support (research)"}

ODRE = ("https://odre.opendatasoft.com/api/explore/v2.1/catalog/datasets/"
        "registre-national-installation-production-stockage-electricite-agrege/exports/csv")
FR_SNAPSHOTS = {  # data.gouv dataset ids of the yearly register snapshots
    "2019-12-31": "5ed5ced55454365371179ef4", "2020-12-31": "6042fecac08756b00d7a57de",
    "2021-12-31": "62355567868a58b8316723e3", "2022-12-31": "64377e959b978c3f19538672",
    "2023-12-31": "65f125f4f1d232d84e924b51", "2024-12-31": "67d8f02e4d7033a78a52ce3d",
    "2025-12-31": "69c4af4e5c9f9567df414fc6"}
NL_SDE = "https://www.rvo.nl/sites/default/files/2026-11/SDE-projecten-in-beheer-okt-2026.xlsx"
NL_PAGE = "https://www.rvo.nl/subsidies-financiering/sde/feiten-en-cijfers"
BFE = ("https://data.geo.admin.ch/ch.bfe.elektrizitaetsproduktionsanlagen/csv/2056/"
       "ch.bfe.elektrizitaetsproduktionsanlagen.zip")
SIZE_BINS = [-np.inf, 2, 10, 30, 36, 100, 250, 400, 500, 750, 1000, 3000, 10000, np.inf]
SIZE_LAB = ["le2", "2_10", "10_30", "30_36", "36_100", "100_250", "250_400", "400_500", "500_750", "750_1000",
            "1000_3000", "3000_10000", "gt10000"]                     # kW; thresholds of the schemes' size rules
META = {"sources": {}, "columns": {}, "value_counts": {}, "totals": {}, "errors": {}}


def get(url, **kw):
    for i in range(4):
        try:
            r = requests.get(url, headers=UA, timeout=900, **kw)
            r.raise_for_status()
            return r
        except Exception as e:
            print(f"GET attempt {i + 1} failed ({type(e).__name__})", flush=True)
            if i == 3:
                raise
            import time
            time.sleep(30 * (i + 1))


def pick(cols, *cands, contains=False):
    low = {str(c).lower(): c for c in cols}
    for c in cands:
        if c.lower() in low:
            return low[c.lower()]
    if contains:
        for c in cands:
            for k, v in low.items():
                if c.lower() in k:
                    return v
    return None


def size_class(kw):
    return pd.cut(pd.to_numeric(kw, errors="coerce"), SIZE_BINS, labels=SIZE_LAB).astype(str)


def yesno(s):
    s = s.astype(str).str.strip().str.lower()
    return np.where(s.isin(["1", "1.0", "true", "ja", "yes"]), "1",
                    np.where(s.isin(["0", "0.0", "false", "nein", "no"]), "0", "na"))


def asof_dates(first_year):
    today = pd.Timestamp.today().normalize()
    d = [pd.Timestamp(f"{y}-12-31") for y in range(first_year, today.year)]
    d.append((today.to_period("M")).to_timestamp(how="end").normalize())
    return d


def stock(u, keys, dates):
    """u: kw, comm, end + keys -> stock in operation at each date"""
    rows = []
    for d in dates:
        a = u[(u.comm.isna() | (u.comm <= d)) & (u.end.isna() | (u.end > d))]
        g = a.groupby(keys, dropna=False, observed=True).agg(mw=("kw", "sum"), units=("kw", "size")).reset_index()
        g["mw"] = g.mw / 1000
        g.insert(0, "asof", d.strftime("%Y-%m-%d"))
        rows.append(g[g.units > 0])
    return pd.concat(rows)


def vc(df, cols, key):
    META["value_counts"][key] = {c: df[c].astype(str).value_counts().head(15).to_dict() for c in cols if c in df}


# ------------------------------------------------------------------ DE: MaStR
def de():
    from open_mastr import Mastr
    import time
    db = Mastr()
    techs = ["solar", "wind", "biomass", "hydro", "storage"]
    for i in range(4):
        try:
            db.download(method="bulk", data=techs)
            break
        except Exception as e:
            print(f"MaStR download attempt {i + 1} failed: {type(e).__name__}", flush=True)
            if i == 3:
                raise
            time.sleep(120 * (i + 1))
    tables = pd.read_sql("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')", db.engine).name.tolist()
    META["columns"]["de_tables"] = tables
    out = []
    for t in techs:
        table = f"{t}_extended"
        if table not in tables:
            META["errors"][f"de_{t}"] = "table missing"; continue
        cols = pd.read_sql(f"SELECT * FROM {table} LIMIT 1", db.engine).columns.tolist()
        META["columns"][f"de_{t}"] = cols
        want = ["EinheitMastrNummer", "Nettonennleistung", "Bruttoleistung", "Inbetriebnahmedatum",
                "DatumEndgueltigeStilllegung", "EinheitBetriebsstatus", "FernsteuerbarkeitDv", "FernsteuerbarkeitNb",
                "Einspeisungsart", "Lage", "WindAnLandOderAufSee", "Land", "EegMaStRNummer", "EegMastrNummer",
                "Batterietechnologie", "Technologie"]
        use = [c for c in want if c in cols]
        u = pd.read_sql(f"SELECT {', '.join(use)} FROM {table}", db.engine)
        vc(u, ["FernsteuerbarkeitDv", "Einspeisungsart", "Lage", "EinheitBetriebsstatus", "Technologie",
               "Batterietechnologie"], f"de_{t}")
        n0 = len(u)
        if "Land" in u:
            u = u[u.Land.isna() | u.Land.astype(str).str.contains("Deutschland")]
        st = u.get("EinheitBetriebsstatus", pd.Series("", index=u.index)).astype(str)
        u = u[~st.str.contains("Planung")]
        # EEG table: EEG commissioning date (counts for the support period) and tender award
        eeg_t = f"{t}_eeg"
        u["eeg_comm"], u["tender"] = pd.NaT, "na"
        ukey = pick(u.columns, "EegMaStRNummer", "EegMastrNummer")
        if eeg_t in tables and ukey:
            ecols = pd.read_sql(f"SELECT * FROM {eeg_t} LIMIT 1", db.engine).columns.tolist()
            META["columns"][f"de_{eeg_t}"] = ecols
            key = pick(ecols, "EegMaStRNummer", "EegMastrNummer")
            c_d = pick(ecols, "EegInbetriebnahmedatum")
            c_z = pick(ecols, "Zuschlagnummer", "ZuschlagsNummer", "Zuschlagsnummer")
            sel = [c for c in (key, c_d, c_z) if c]
            if key:
                e = pd.read_sql(f"SELECT {', '.join(sel)} FROM {eeg_t}", db.engine).drop_duplicates(key)
                m = u[[ukey]].merge(e.rename(columns={key: "_k"}), left_on=ukey, right_on="_k", how="left")
                if c_d:
                    u["eeg_comm"] = pd.to_datetime(m[c_d].values, errors="coerce")
                if c_z:
                    z = m[c_z].astype(str).str.strip()
                    u["tender"] = np.where(z.isin(["", "nan", "None"]), "0", "1")
        kw = pd.to_numeric(u.get("Nettonennleistung"), errors="coerce")
        if "Bruttoleistung" in u:
            kw = kw.fillna(pd.to_numeric(u.Bruttoleistung, errors="coerce"))
        comm = pd.to_datetime(u.Inbetriebnahmedatum, errors="coerce")
        eegc = pd.to_datetime(u.eeg_comm, errors="coerce")
        f = u.get("Einspeisungsart", pd.Series("", index=u.index)).astype(str).str.lower()
        lage = (u["WindAnLandOderAufSee"] if "WindAnLandOderAufSee" in u else
                u.get("Lage", pd.Series("", index=u.index))).astype(str)
        d = pd.DataFrame({
            "tech": t, "kw": kw.values, "comm": comm.values,
            "end": pd.to_datetime(u.get("DatumEndgueltigeStilllegung"), errors="coerce").values,
            "lage": np.where(lage.str.contains("See"), "offshore", np.where(lage.str.contains("Land"), "onshore",
                             np.where(lage.str.contains("Freifl|Bauliche|Gebäude|Geb"), lage.str[:24], "na"))),
            "feed": np.select([f.str.contains("voll"), f.str.contains("teil"), f.str.contains("keine")],
                              ["full", "partial", "none"], "na"),
            "size": size_class(kw).values,
            "comm_year": comm.dt.year.fillna(0).astype(int).values,
            "eeg_year": eegc.dt.year.fillna(0).astype(int).values,
            "dv": yesno(u["FernsteuerbarkeitDv"]) if "FernsteuerbarkeitDv" in u else "na",
            "tender": u.tender.values})
        d = d[d.kw.notna() & (d.kw > 0) & d.comm.notna()]
        META["totals"][f"de_{t}"] = dict(units_read=int(n0), units_used=int(len(d)),
                                         gw_in_operation=round(float(d.kw[d.end.isna()].sum()) / 1e6, 2))
        print(f"DE {t}: {META['totals'][f'de_{t}']}", flush=True)
        out.append(stock(d, ["tech", "lage", "feed", "size", "comm_year", "eeg_year", "dv", "tender"],
                         asof_dates(2015)))
    return pd.concat(out)


# ------------------------------------------------------------------ FR: register snapshots
def fr_read(content):
    for sep in (";", ","):
        try:
            d = pd.read_csv(io.BytesIO(content), sep=sep, low_memory=False, encoding_errors="replace")
            if d.shape[1] > 5:
                return d
        except Exception:
            pass
    raise ValueError("unreadable csv")


def fr_snapshot_csv(ds_id):
    js = get(f"https://www.data.gouv.fr/api/1/datasets/{ds_id}/").json()
    res = [r for r in js.get("resources", []) if str(r.get("format", "")).lower() == "csv"
           or str(r.get("url", "")).lower().endswith(".csv")]
    res.sort(key=lambda r: ("agrege" not in str(r.get("url", "")).lower() and "agrég" not in str(r.get("title", "")).lower(),
                            -(r.get("filesize") or 0)))
    if not res:
        raise ValueError("no csv resource")
    return get(res[0]["url"]).content


def fr_agg(d, snap):
    c_fil = pick(d.columns, "filiere", "Filière", "codefiliere")
    c_tec = pick(d.columns, "technologie", "Technologie")
    c_mw = pick(d.columns, "puismaxinstallee", "puisMaxInstallee", "Puissance maximale installée", contains=True)
    c_dt = pick(d.columns, "datemiseenservice", "dateMiseEnservice", "dateMiseEnService", contains=True)
    c_n = pick(d.columns, "nbinstallations", "nbInstallations", "Nombre d'installations", contains=True)
    c_dd = pick(d.columns, "datedeconnexion", "dateDeconnexion", contains=True)
    c_reg = pick(d.columns, "regime", "Régime")
    META["columns"][f"fr_{snap}"] = [str(c) for c in d.columns]
    vc(d, [c for c in d.columns if re.search(r"regime|r.gime|contrat|soutien|typo|alimentation|mode", str(c), re.I)],
       f"fr_{snap}")
    kw = pd.to_numeric(d[c_mw].astype(str).str.replace(",", "."), errors="coerce")
    if c_dd:
        gone = pd.to_datetime(d[c_dd], errors="coerce", format="mixed", dayfirst=True)
        kw = kw.where(gone.isna() | (gone > pd.Timestamp(snap)))
    dt = pd.to_datetime(d[c_dt], errors="coerce", format="mixed", dayfirst=True) if c_dt else pd.Series(pd.NaT, index=d.index)
    n = pd.to_numeric(d[c_n], errors="coerce").fillna(1) if c_n else pd.Series(1, index=d.index)
    a = pd.DataFrame({"filiere": d[c_fil].astype(str) if c_fil else "na",
                      "technologie": d[c_tec].astype(str) if c_tec else "na",
                      "regime": d[c_reg].astype(str) if c_reg else "na",
                      "aggregated": np.where(n > 1, "1", "0"),
                      "size": size_class(kw / n.clip(lower=1)),           # per-installation size for aggregated rows
                      "comm_year": dt.dt.year.fillna(0).astype(int), "kw": kw, "n": n})
    a = a[a.kw.notna() & (a.kw > 0)]
    g = a.groupby(["filiere", "technologie", "regime", "aggregated", "size", "comm_year"]).agg(
        mw=("kw", "sum"), units=("n", "sum")).reset_index()
    g["mw"] = g.mw / 1000
    g.insert(0, "snapshot", snap)
    META["totals"][f"fr_{snap}"] = {k: round(float(v), 1) for k, v in g.groupby("filiere").mw.sum().items()}
    print(f"FR {snap}: rows {len(d)}, MW by filiere {META['totals'][f'fr_{snap}']}", flush=True)
    return g


def fr():
    out = []
    try:
        out.append(fr_agg(fr_read(get(ODRE, params={"delimiter": ";"}).content), "current"))
    except Exception as e:
        META["errors"]["fr_current"] = repr(e)[:200]; print(f"FR current failed: {type(e).__name__}", flush=True)
    for snap, ds in FR_SNAPSHOTS.items():
        try:
            out.append(fr_agg(fr_read(fr_snapshot_csv(ds)), snap))
        except Exception as e:
            META["errors"][f"fr_{snap}"] = repr(e)[:200]; print(f"FR {snap} failed: {type(e).__name__}", flush=True)
    return pd.concat(out) if out else None


# ------------------------------------------------------------------ NL: SDE projects
def nl_xlsx_url():
    try:
        html = get(NL_PAGE).text
        m = re.findall(r'href="([^"]*SDE-projecten-in-beheer[^"]*\.xlsx)"', html, re.I)
        if m:
            u = m[0]
            return u if u.startswith("http") else "https://www.rvo.nl" + u
    except Exception:
        pass
    return NL_SDE


def nl():
    url = nl_xlsx_url()
    META["sources"]["NL_file"] = url
    raw = get(url).content
    xl = pd.ExcelFile(io.BytesIO(raw))
    META["columns"]["nl_sheets"] = xl.sheet_names
    best = None
    keys = ("vermogen", "capaciteit", " mw", "(mw)", "categorie", "regeling", "ronde", "techn", "productie")
    for sh in xl.sheet_names:
        d0 = pd.read_excel(xl, sh, header=None, nrows=40)
        META["value_counts"][f"nl_head_{sh}"] = d0.head(8).astype(str).values.tolist()
        nstr = d0.apply(lambda r: sum(isinstance(v, str) for v in r), axis=1)
        hit = [i for i in range(len(d0)) if nstr[i] >= 3 and any(k in " ".join(map(str, d0.iloc[i].tolist())).lower() for k in keys)]
        i = hit[0] if hit else int(nstr.idxmax())
        d = pd.read_excel(xl, sh, header=i)
        if best is None or len(d) > len(best):
            best = d
    d = best
    cols = [str(c) for c in d.columns]
    META["columns"]["nl"] = cols
    c_round = pick(d.columns, "Ronde", "Regeling", "Jaar", "Subsidieronde", contains=True)
    c_cat = pick(d.columns, "Categorie", "Technologie", contains=True)
    c_mw = pick(d.columns, "Vermogen (MW)", "Vermogen", "Capaciteit", "MW", contains=True)
    c_st = pick(d.columns, "Gerealiseerd", "Status", "Realisatie", contains=True)
    c_prov = pick(d.columns, "Provincie", contains=True)
    vc(d, [c for c in (c_round, c_cat, c_st) if c], "nl")
    c_eur = pick(d.columns, "Maximale subsidie [€]", "Maximale subsidie", contains=True)
    c_yr = pick(d.columns, "Ingebruikname jaar", "Ingebruikname", contains=True)
    c_opst = pick(d.columns, "Opstelling zon-pv", "Opstelling", contains=True)
    c_lt = pick(d.columns, "Looptijd [jr.]", "Looptijd", contains=True)
    mw = pd.to_numeric(d[c_mw], errors="coerce") if c_mw else pd.Series(np.nan, index=d.index)
    if c_mw and "kw" in str(c_mw).lower():
        mw = mw / 1000
    a = pd.DataFrame({"round": d[c_round].astype(str) if c_round else "na",
                      "category": d[c_cat].astype(str) if c_cat else "na",
                      "realised": d[c_st].astype(str) if c_st else "na",
                      "setup": d[c_opst].astype(str) if c_opst else "na",
                      "in_use_year": pd.to_numeric(d[c_yr], errors="coerce").fillna(0).astype(int) if c_yr else 0,
                      "term_y": pd.to_numeric(d[c_lt], errors="coerce").fillna(0).astype(int) if c_lt else 0,
                      "mw": mw, "max_subsidy_eur": pd.to_numeric(d[c_eur], errors="coerce") if c_eur else np.nan})
    a = a[a["round"].str.contains("SDE", na=False)]
    g = a.groupby(["round", "category", "realised", "setup", "in_use_year", "term_y"], dropna=False).agg(
        mw=("mw", "sum"), max_subsidy_eur=("max_subsidy_eur", "sum"), projects=("round", "size")).reset_index()
    vc(d, [c for c in (c_opst, c_yr) if c], "nl_extra")
    META["totals"]["nl"] = dict(projects=int(len(a)), mw=round(float(a.mw.sum()), 1), col_round=str(c_round),
                                col_cat=str(c_cat), col_mw=str(c_mw), col_status=str(c_st), col_prov=str(c_prov))
    print(f"NL SDE: {META['totals']['nl']}", flush=True)
    return g


# ------------------------------------------------------------------ CH: BFE plant list
def ch():
    z = zipfile.ZipFile(io.BytesIO(get(BFE).content))
    files = z.namelist()
    META["columns"]["ch_files"] = files
    name = next(n for n in files if n.lower().endswith("electricityproductionplant.csv"))
    p = pd.read_csv(z.open(name), low_memory=False)
    META["columns"]["ch"] = list(p.columns)
    vc(p, ["SubCategory", "PlantCategory", "MainCategory"], "ch")
    # code lists (subcat_2 = PV ...) shipped in the zip
    for n in files:
        if re.search(r"(subcategory|plantcategory|maincategory).*\.csv$", n, re.I):
            try:
                META["value_counts"][f"ch_codes_{Path(n).stem}"] = pd.read_csv(z.open(n)).head(40).astype(str).to_dict("records")
            except Exception:
                pass
    kw = pd.to_numeric(p[pick(p.columns, "TotalPower")], errors="coerce")
    comm = pd.to_datetime(p[pick(p.columns, "BeginningOfOperation")], errors="coerce")
    d = pd.DataFrame({"subcategory": p.SubCategory.astype(str), "plantcategory": p.get("PlantCategory", "na").astype(str),
                      "size": size_class(kw), "comm_year": comm.dt.year.fillna(0).astype(int), "kw": kw, "comm": comm,
                      "end": pd.NaT})
    d = d[d.kw.notna() & (d.kw > 0)]
    META["totals"]["ch"] = dict(units=int(len(d)), gw=round(float(d.kw.sum()) / 1e6, 2))
    print(f"CH BFE: {META['totals']['ch']}", flush=True)
    return stock(d, ["subcategory", "plantcategory", "size", "comm_year"], asof_dates(2015))


# ------------------------------------------------------------------ main
def inspect():
    for name, url, kw in (("ODRÉ current (5 rows)", ODRE, {"params": {"delimiter": ";", "limit": 5}}),
                          ("RVO page", NL_PAGE, {}), ("BFE zip", BFE, {})):
        try:
            r = get(url, **kw)
            print(f"{name}: HTTP {r.status_code}, {len(r.content)} bytes", flush=True)
            if "ODR" in name:
                print("  columns:", list(fr_read(r.content).columns), flush=True)
        except Exception as e:
            print(f"{name}: FAILED {type(e).__name__}", flush=True)
    print("NL xlsx:", "found" if nl_xlsx_url() != NL_SDE else "fallback url", flush=True)


def build(parts):
    OUT.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    META["built_utc"] = pd.Timestamp.utcnow().strftime("%Y-%m-%d %H:%M")
    META["sources"].update({
        "DE": "Marktstammdatenregister - (c) Bundesnetzagentur, dl-de/by-2-0 (open-mastr bulk export)",
        "FR": "Registre national des installations de production et de stockage d'électricité (ODRÉ / data.gouv), "
              "Licence Ouverte 2.0",
        "NL": "RVO, SDE-projecten in beheer (rvo.nl, feiten en cijfers)",
        "CH": "BFE Elektrizitätsproduktionsanlagen (opendata.swiss / geo.admin.ch), open use with source"})
    jobs = {"de": (de, "de_mastr_stock.csv.gz"), "fr": (fr, "fr_register.csv.gz"), "nl": (nl, "nl_sde.csv.gz"),
            "ch": (ch, "ch_bfe.csv.gz")}
    rc = 0
    for p in parts:
        fn, fname = jobs[p]
        try:
            df = fn()
            if df is not None and len(df):
                df.to_csv(OUT / fname, index=False, float_format="%.3f")
                print(f"{p}: {len(df)} rows -> {fname} ({(OUT / fname).stat().st_size // 1024} kB)", flush=True)
        except Exception as e:
            META["errors"][p] = repr(e)[:300]
            print(f"{p} FAILED: {type(e).__name__}", flush=True)
            rc = 1
    mfile = OUT / f"meta_{'_'.join(parts)}.json"           # one meta per job: parallel jobs must not conflict
    old = {}
    if mfile.exists():
        try:
            old = json.loads(mfile.read_text())
        except Exception:
            pass
    for k in ("columns", "value_counts", "totals", "errors", "sources"):
        old.setdefault(k, {}).update(META[k])
    old["built_utc"] = META["built_utc"]
    old["errors"] = {k: v for k, v in old["errors"].items() if k in META["errors"]}
    mfile.write_text(json.dumps(old, indent=1, ensure_ascii=False, default=str))
    return rc


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "build"
    if mode == "inspect":
        inspect(); sys.exit(0)
    sys.exit(build(sys.argv[2:] or ["fr", "nl", "ch", "de"]))
