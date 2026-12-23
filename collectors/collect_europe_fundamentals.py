#!/usr/bin/env python3
"""ENTSO-E fundamentals for the wider European market (beyond CH and its four neighbours), hourly.

Why (29 Nov 2026, scarcity chat): scarcity days are regional; the Swiss price follows a continental balance (wind and
solar droughts, nuclear and thermal availability, hydro, demand) that our CH/DE/FR/IT/AT data only partly show.

ENTSO-E Transparency Platform REST API (secret ENTSOE_TOKEN; without it the script skips):
  A75 / A16  actual generation per production type  -> data/entsoe/europe/gen_<zone>_<year>.csv   (MW, one column per
             type; consumption series such as pumped-storage pumping get the suffix "_cons")
  A65 / A16  actual total load                      -> data/entsoe/europe/load_<zone>_<year>.csv  (actual_mw)
  A44        day-ahead prices                       -> data/entsoe/europe/price_<zone>_<year>.csv (eur_mwh)
  A69 / A01  TSO day-ahead wind / solar forecasts   -> data/entsoe/europe/wsfc_<zone>_<year>.csv (MW, columns solar,
             wind_offshore, wind_onshore; part "wsfc", added 4 Dec 2026 as a benchmark for the multizone MW
             forecasts; not in the default parts). Stored as ENTSO-E holds them now (latest version), so for a
             benchmark only, not as a point-in-time model input.
  gen15 / load15 / wsfc15 (added 19 Dec 2026, user: solar / wind / load forecasts quarter-hourly): the same documents
             at the NATIVE resolution (15 min where the zone publishes 15 min, else 30 / 60 min), not averaged to
             hours -> data/entsoe/europe/<part>15_<zone>_<year>.csv (ts_utc = interval start). Not in the default
             parts; the hourly files are unchanged.
  price15 (added 22 Dec 2026): A44 day-ahead prices at the
             auction's native MTU (15 min from the SDAC 15-min go-live, 60 min before) -> price15_<zone>_<year>.csv
             (eur_mwh, ts_utc = interval start). Not in the default parts; price_<zone>_<year>.csv is unchanged.
  A68 / A33  installed capacity per type (yearly)   -> data/entsoe/europe/installed_<zone>.csv
  A71 / A33  installed capacity per production unit -> data/entsoe/europe/units_<zone>.csv (part "units", added 1 Dec
             2026 for the supply-margin input, task 77): one row per (year, unit), units >= 100 MW, columns year,
             unit_eic, unit_name, psr, type, voltage_kv, installed_mw, first_seen_utc. ENTSO-E publishes the list
             for year Y about a week before Y starts, so the current and the next year are refreshed every run.
             first_seen_utc = first run that saw the row (for years backfilled on 1 Dec 2026 that is the backfill
             date, not the publication date). Rows dropped by ENTSO-E later are kept.
  A73 / A16  actual generation per generation unit -> data/entsoe/europe/unitgen_<zone>_<year>.csv (part "unitgen",
             added 6 Dec 2026 for the plant-bids thread: revealed bid thresholds per unit / owner for the PyPSA member;
             not in the default parts). Hourly mean MW, one column per generation-unit EIC (suffix "_cons" for pumping
             consumption series); unit names and types in unitgen_names_<zone>_<year>.csv (eic, name, psr, type, first_seen).
             The API serves at most one day per request, so a year is ~365 requests; run per zone for a backfill.
Past years are fetched once; the current and previous year are refreshed every run (realised data get revised for a
few weeks; for point-in-time model inputs use only values of D-2 and older).

    python collect_europe_fundamentals.py                    # 2021 .. current year, all zones, all parts
    python collect_europe_fundamentals.py --years 2025 2026 --zones NL BE --parts gen load
    python collect_europe_fundamentals.py --years 2023 --zones SI --parts gen --force   # repair a gap in a past year
    python collect_europe_fundamentals.py --zone-set sdac --parts gen load price installed   # other SDAC zones
    python collect_europe_fundamentals.py --parts units --years 2021 2022 2023 2024 2025 2026 2027   # unit backfill
    python collect_europe_fundamentals.py --parts unitgen --zones CH --years 2026        # per-unit output, one zone
"""
import argparse
import os
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

import entsoe_api

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "entsoe" / "europe"
FIRST_YEAR = 2021
ZONES = {
    "DE_LU": "10Y1001A1001A82H", "FR": "10YFR-RTE------C", "IT_NORTH": "10Y1001A1001A73I", "AT": "10YAT-APG------L",
    "CH": "10YCH-SWISSGRIDZ", "NL": "10YNL----------L", "BE": "10YBE----------2", "PL": "10YPL-AREA-----S",
    "CZ": "10YCZ-CEPS-----N", "SK": "10YSK-SEPS-----K", "HU": "10YHU-MAVIR----U", "SI": "10YSI-ELES-----O",
    "ES": "10YES-REE------0", "DK_1": "10YDK-1--------W", "SE_3": "10Y1001A1001A46L", "NO_2": "10YNO-2--------T",
}
# Rest of SDAC (3 Dec 2026, Multizone / PriceFM threads: joint model over all SDAC zones + CH). Collected only with
# --zone-set sdac (these zones only) or --zone-set all; the default set "core" keeps the 16 zones above unchanged.
ZONES_SDAC_EXTRA = {
    "BG": "10YCA-BULGARIA-R", "HR": "10YHR-HEP------M", "DK_2": "10YDK-2--------M", "EE": "10Y1001A1001A39I",
    "FI": "10YFI-1--------U", "GR": "10YGR-HTSO-----Y", "LT": "10YLT-1001A0008Q", "LV": "10YLV-1001A00074",
    "PT": "10YPT-REN------W", "RO": "10YRO-TEL------P",
    "IT_CNOR": "10Y1001A1001A70O", "IT_CSUD": "10Y1001A1001A71M", "IT_SUD": "10Y1001A1001A788",
    "IT_CALA": "10Y1001C--00096J", "IT_SICI": "10Y1001A1001A75E", "IT_SARD": "10Y1001A1001A74G",
    "NO_1": "10YNO-1--------2", "NO_3": "10YNO-3--------J", "NO_4": "10YNO-4--------9", "NO_5": "10Y1001A1001A48H",
    "SE_1": "10Y1001A1001A44P", "SE_2": "10Y1001A1001A45N", "SE_4": "10Y1001A1001A47J",
}
ZONE_SETS = {"core": ZONES, "sdac": ZONES_SDAC_EXTRA, "all": {**ZONES, **ZONES_SDAC_EXTRA}}
PSR = {"B01": "biomass", "B02": "lignite", "B03": "coal_gas", "B04": "gas", "B05": "hard_coal", "B06": "oil",
       "B07": "oil_shale", "B08": "peat", "B09": "geothermal", "B10": "hydro_pumped", "B11": "hydro_ror",
       "B12": "hydro_reservoir", "B13": "marine", "B14": "nuclear", "B15": "other_renewable", "B16": "solar",
       "B17": "waste", "B18": "wind_offshore", "B19": "wind_onshore", "B20": "other", "B25": "energy_storage"}


def ymdhm(t):
    return t.strftime("%Y%m%d%H%M")


def parse_by_type(xml_bytes) -> pd.DataFrame:
    """A75 / A68 documents: one column per production type (suffix _cons for consumption series)."""
    if not xml_bytes:
        return pd.DataFrame()
    root = ET.fromstring(xml_bytes)
    cols = {}
    for ts in entsoe_api.children(root, "TimeSeries"):
        psr = entsoe_api.find(ts, "psrType")
        name = PSR.get(psr.text, psr.text) if psr is not None else "total"
        if entsoe_api.find(ts, "outBiddingZone_Domain.mRID") is not None:
            name += "_cons"
        vals = {}
        for per in entsoe_api.children(ts, "Period"):
            for t, v in entsoe_api.period_points(ts, per):      # A03 runs of equal values filled (4 Dec 2026)
                vals[t] = v
        s = pd.Series(vals, dtype=float)
        cols[name] = s if name not in cols else pd.concat([cols[name], s])
    df = pd.DataFrame({k: v[~v.index.duplicated(keep="last")] for k, v in cols.items()}).sort_index()
    return df


def parse_price(xml_bytes, native=False) -> pd.Series:
    """A44: price.amount per point (entsoe_api.parse_series reads 'quantity'). Curve type A03: a position without a
    point repeats the previous price, up to the period end (fixed 1 Dec 2026: before, a run of equal prices such as
    several 0 €/MWh hours was stored as missing hours)."""
    if not xml_bytes:
        return pd.Series(dtype=float)
    root = ET.fromstring(xml_bytes)
    vals = {}
    for ts in entsoe_api.children(root, "TimeSeries"):
        # DE_LU / AT carry two auctions: classification sequence 1 = SDAC, 2 = EXAA (fixed 7 Dec 2026: before, both
        # series were read into the same hours and whichever came last was stored). Keep sequence 1 only.
        seq = entsoe_api.find(ts, "classificationSequence_AttributeInstanceComponent.position")
        if seq is not None and seq.text and seq.text.strip() != "1":
            continue
        # Since 2 Dec 2026 the A44 answer for CZ also lists the intraday auctions IDA1-3 (contract type A07, sequences
        # 1-3); the day-ahead auction is contract A01. Keep A01 only (series without a contract type are kept as before).
        ct = entsoe_api.find(ts, "contract_MarketAgreement.type")
        if ct is not None and ct.text and ct.text.strip() != "A01":
            continue
        for per in entsoe_api.children(ts, "Period"):
            start = pd.Timestamp(entsoe_api.find(per, "start").text)
            end = pd.Timestamp(entsoe_api.find(per, "end").text)
            step = pd.Timedelta(minutes=int(entsoe_api.find(per, "resolution").text[2:-1]))
            pts = {int(entsoe_api.find(p, "position").text): float(entsoe_api.find(p, "price.amount").text)
                   for p in entsoe_api.children(per, "Point")}
            last = None
            for i in range(1, int((end - start) / step) + 1):
                last = pts.get(i, last)
                if last is not None:
                    vals[start + (i - 1) * step] = last
    s = pd.Series(vals, dtype=float).sort_index()
    if native:                              # price15: the auction's own MTU (15 min since SDAC 15-min go-live)
        return s
    return s.resample("1h").mean().dropna() if len(s) else s


WITHDRAWN_MIN_MW = 5000     # same floor as the readers' physical cap (spot-ensemble entsoe_gen_physical, PR 270)


def drop_withdrawn(df, new, prev):
    """Blank, in place, stored generation values that the source has withdrawn AND that are physically implausible.

    The merge keeps every stored value the new fetch does not give (ordinary gaps, failed quarters, dropped points
    must not delete good history). One exception (AT pumped consumption 16 and 22 Dec 2026, ~1-2 million MW, later
    withdrawn by ENTSO-E but kept here): a cell is blanked only when (1) the fetch answered that hour (the hour is in
    `new` with at least one value) but gives no value for that column, and (2) the stored value is above
    max(WITHDRAWN_MIN_MW, 3 x the column's stored 99.9th percentile). The old value stays in the as-fetched vintage
    log (vintage.py capture writes value empty, old = the blanked value). Returns the number of cells blanked."""
    answered = new.index[new.notna().any(axis=1)]
    n = 0
    for col in prev.columns:
        old = prev[col].reindex(answered)
        gone = old.notna() & (new[col].reindex(answered).isna() if col in new.columns else True)
        if not gone.any():
            continue
        cap = max(WITHDRAWN_MIN_MW, 3 * float(prev[col].abs().quantile(0.999)))
        bad = gone & (old.abs() > cap)
        if bad.any():
            df.loc[bad[bad].index, col] = float("nan")
            n += int(bad.sum())
    return n


RECENT_DAYS = None     # --recent-days N: only the last N days (daily refresh, 9 Dec 2026); None = whole years


def quarters(y):
    end = min(datetime(y + 1, 1, 1, tzinfo=timezone.utc),
              datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) + timedelta(days=1))
    if RECENT_DAYS:
        q0 = max(datetime(y, 1, 1, tzinfo=timezone.utc),
                 datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=RECENT_DAYS))
        if q0 < end:
            yield q0, end
        return
    for m in (1, 4, 7, 10):
        q0 = datetime(y, m, 1, tzinfo=timezone.utc)
        q1 = min(end, datetime(y + (m == 10), 1 if m == 10 else m + 3, 1, tzinfo=timezone.utc))
        if q0 < q1:
            yield q0, q1


def collect(token, part, zone, eic, y):
    native = part.endswith("15")            # gen15 / load15 / wsfc15 / price15: native resolution, no hourly mean
    part = part[:-2] if native else part
    frames = []
    for q0, q1 in quarters(y):
        if part == "gen":
            params = {"documentType": "A75", "processType": "A16", "in_Domain": eic}
        elif part == "load":
            params = {"documentType": "A65", "processType": "A16", "outBiddingZone_Domain": eic}
        elif part == "wsfc":
            params = {"documentType": "A69", "processType": "A01", "in_Domain": eic}
        else:
            params = {"documentType": "A44", "in_Domain": eic, "out_Domain": eic}
        params.update(periodStart=ymdhm(q0), periodEnd=ymdhm(q1))
        try:
            raw = entsoe_api.fetch(token, params)
            entsoe_api.check_units(raw, entsoe_api.PRICE_EUR if part == "price" else entsoe_api.POWER,
                                   f"{part} {zone} {q0.date()}")      # raises: the quarter is not stored
            if part in ("gen", "wsfc"):
                df = parse_by_type(raw)
                if not native:
                    df = df.resample("1h").mean() if len(df) else df
            elif part == "load" and native:
                df = parse_by_type(raw)
                df = df.iloc[:, :1].set_axis(["actual_mw"], axis=1) if len(df) else df
            elif part == "load":
                s = entsoe_api.parse_series(raw, complete_hours=True); df = s.to_frame("actual_mw") if len(s) else pd.DataFrame()
            else:
                s = parse_price(raw, native); df = s.to_frame("eur_mwh") if len(s) else pd.DataFrame()
            if len(df):
                frames.append(df)
        except Exception as e:     # keep the other quarters; the merge below keeps older values
            print("  FAILED", part, zone, y, q0.date(), str(e)[:200])
        time.sleep(1)
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames).sort_index()
    df = df[~df.index.duplicated(keep="last")]
    df.index = pd.DatetimeIndex(df.index).tz_convert("UTC")
    df = df[(df.index >= pd.Timestamp(f"{y}-01-01", tz="UTC")) & (df.index < pd.Timestamp(f"{y + 1}-01-01", tz="UTC"))]
    df.index.name = "ts_utc"
    return df.round(1)


def days(y):
    """One-day windows of year y (UTC midnights) up to now; A73 is served for at most one day per request."""
    d = datetime(y, 1, 1, tzinfo=timezone.utc)
    end = min(datetime(y + 1, 1, 1, tzinfo=timezone.utc), datetime.now(timezone.utc))
    while d < end:
        yield d, min(d + timedelta(days=1), end)
        d += timedelta(days=1)


def parse_unitgen(xml_bytes, names):
    """A73 document: one TimeSeries per generation unit (MktPSRType/PowerSystemResources mRID + name, psrType).
    Returns {column: pd.Series}; fills names[eic] = (name, psr). Consumption series (pumping) get the suffix _cons."""
    cols = {}
    if not xml_bytes:
        return cols
    for ts in entsoe_api.children(ET.fromstring(xml_bytes), "TimeSeries"):
        res = entsoe_api.find(ts, "PowerSystemResources")
        eic = getattr(entsoe_api.find(res, "mRID"), "text", None) if res is not None else None
        if eic is None:
            eic = getattr(entsoe_api.find(ts, "registeredResource.mRID"), "text", None)
        if eic is None:
            continue
        psr = getattr(entsoe_api.find(ts, "psrType"), "text", None)
        names.setdefault(eic, (getattr(entsoe_api.find(res, "name"), "text", None) if res is not None else None, psr))
        col = eic + ("_cons" if entsoe_api.find(ts, "outBiddingZone_Domain.mRID") is not None else "")
        vals = {}
        for per in entsoe_api.children(ts, "Period"):
            for t, v in entsoe_api.period_points(ts, per):
                vals[t] = v
        s = pd.Series(vals, dtype=float)
        cols[col] = s if col not in cols else pd.concat([cols[col], s])
    return cols


# A73 is published per control area: zones made of several control areas are queried area by area (6 Dec 2026:
# DE_LU under its bidding-zone code returned no data for 2023-26).
UNITGEN_DOMAINS = {"DE_LU": ["10YDE-EON------1", "10YDE-VE-------2", "10YDE-RWENET---I", "10YDE-ENBW-----N"]}


def collect_unitgen(token, zone, eic, y, names):
    """Hourly mean MW per generation unit for year y, one request per day and domain (failed days are skipped and logged)."""
    frames, failed = [], 0
    for d0, d1 in days(y):
        cols = {}
        try:
            for dom in UNITGEN_DOMAINS.get(zone, [eic]):
                p = {"documentType": "A73", "processType": "A16", "in_Domain": dom,
                     "periodStart": ymdhm(d0), "periodEnd": ymdhm(d1)}
                raw = entsoe_api.fetch(token, p)
                entsoe_api.check_units(raw, entsoe_api.POWER, f"unitgen {zone} {d0.date()}")
                for k, v in parse_unitgen(raw, names).items():
                    cols[k] = v if k not in cols else pd.concat([cols[k], v])
                time.sleep(0.3)
            if cols:
                df = pd.DataFrame({k: v[~v.index.duplicated(keep="last")] for k, v in cols.items()}).sort_index()
                df.index = pd.DatetimeIndex(df.index).tz_convert("UTC")
                frames.append(df.resample("1h").mean())
        except Exception as e:
            failed += 1
            print("  FAILED unitgen", zone, d0.date(), str(e)[:200])
        time.sleep(0.3)
    print(f"  unitgen {zone} {y}: {len(frames)} days with data, {failed} failed")
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames).sort_index()
    df = df.T.groupby(level=0).last().T if df.columns.duplicated().any() else df
    df = df[~df.index.duplicated(keep="last")]
    df.index.name = "ts_utc"
    return df.round(0)


def store_unitgen_names(zone, y, names):
    """Per zone and year (parallel backfill jobs of one zone must not write the same file)."""
    if not names:
        return
    f = OUT / f"unitgen_names_{zone}_{y}.csv"
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    df = pd.DataFrame([dict(eic=k, name=v[0], psr=v[1], type=PSR.get(v[1], v[1]), first_seen_utc=today)
                       for k, v in names.items()])
    if f.exists():
        prev = pd.read_csv(f)
        df = pd.concat([prev, df]).drop_duplicates("eic", keep="first") if len(df) else prev
    if len(df):
        df.sort_values(["type", "eic"]).to_csv(f, index=False)


def installed(token, zone, eic, years):
    rows = []
    for y in years:
        p = {"documentType": "A68", "processType": "A33", "in_Domain": eic,
             "periodStart": f"{y}01010000", "periodEnd": f"{y}12310000"}
        try:
            df = parse_by_type(entsoe_api.fetch(token, p))
            if len(df):
                rows.append(df.iloc[[0]].assign(year=y))
        except Exception as e:
            print("  FAILED installed", zone, y, str(e)[:200])
        time.sleep(1)
    return pd.concat(rows).set_index("year") if rows else pd.DataFrame()


def parse_units(xml_bytes) -> pd.DataFrame:
    """A71 document: one TimeSeries per production unit and year (registeredResource.mRID / .name, psrType,
    voltage_PowerSystemResources.highVoltageLimit) with one yearly point (installed MW). The list year is taken
    from the period start (CET midnight 1 Jan = 23:00 UTC the day before): a request that crosses a year boundary
    returns the lists of both years."""
    if not xml_bytes:
        return pd.DataFrame()
    root = ET.fromstring(xml_bytes)
    rows = []
    for ts in entsoe_api.children(root, "TimeSeries"):
        leaf = {entsoe_api.local(x.tag): x.text for x in ts.iter() if len(x) == 0 and x.text and x.text.strip()}
        eic = leaf.get("registeredResource.mRID")
        res = entsoe_api.find(ts, "PowerSystemResources")           # older layout, kept as a fallback
        if eic is None and res is not None and entsoe_api.find(res, "mRID") is not None:
            eic = entsoe_api.find(res, "mRID").text
            leaf.setdefault("registeredResource.name", getattr(entsoe_api.find(res, "name"), "text", None))
        per = entsoe_api.find(ts, "Period")
        st = entsoe_api.find(per, "start") if per is not None else None
        qs = [float(q.text) for q in ts.iter() if entsoe_api.local(q.tag) == "quantity" and q.text]
        if eic is None or not qs or st is None:
            continue
        psr = leaf.get("psrType")
        volt = next((v for k, v in leaf.items() if k.endswith("highVoltageLimit")), None)
        rows.append(dict(year=(pd.Timestamp(st.text) + pd.Timedelta(hours=12)).year, unit_eic=eic,
                         unit_name=leaf.get("registeredResource.name"), psr=psr, type=PSR.get(psr, psr),
                         voltage_kv=float(volt) if volt else None, installed_mw=qs[-1]))
    return pd.DataFrame(rows)


def units(token, zone, eic, years):
    """Per-unit list, one request per year."""
    frames, ok = [], []
    for y in years:
        p = {"documentType": "A71", "processType": "A33", "in_Domain": eic,
             "periodStart": f"{y}01010000", "periodEnd": f"{y}12310000"}
        try:
            df = parse_units(entsoe_api.fetch(token, p))
            ok.append(y)
            if len(df):
                frames.append(df[df.year == y])
        except Exception as e:
            print("  FAILED units", zone, y, str(e)[:200])
        time.sleep(1)
    cols = ["year", "unit_eic", "unit_name", "psr", "type", "voltage_kv", "installed_mw"]
    return (pd.concat(frames)[cols] if frames else pd.DataFrame(columns=cols)), ok


def store_units(zone, df):
    """Merge into units_<zone>.csv: newest values win, first_seen_utc kept from the first run that saw the row."""
    f = OUT / f"units_{zone}.csv"
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    df = df.assign(first_seen_utc=today)
    if f.exists():
        prev = pd.read_csv(f)
        seen = prev.set_index(["year", "unit_eic"]).first_seen_utc
        df = df.set_index(["year", "unit_eic"])
        df["first_seen_utc"] = seen.reindex(df.index).fillna(df.first_seen_utc).values
        df = pd.concat([prev.set_index(["year", "unit_eic"]), df])
        df = df[~df.index.duplicated(keep="last")].reset_index()
    df = df.drop_duplicates(["year", "unit_eic"], keep="last").sort_values(["year", "type", "unit_eic"])
    df = df[["year", "unit_eic", "unit_name", "psr", "type", "voltage_kv", "installed_mw", "first_seen_utc"]]
    if len(df):
        df.to_csv(f, index=False)
    return df


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", nargs="*", type=int)
    ap.add_argument("--zones", nargs="*")
    ap.add_argument("--zone-set", choices=list(ZONE_SETS), default="core",
                    help="core = the 16 original zones (default); sdac = the 23 other SDAC zones; all = both")
    ap.add_argument("--parts", nargs="*", default=["gen", "load", "price", "installed", "units"])
    ap.add_argument("--force", action="store_true", help="re-fetch past years that are already stored (gap repair)")
    ap.add_argument("--recent-days", type=int, default=None,
                    help="daily refresh: fetch only the last N days of gen / load / price and merge them into the "
                         "year files (newer values win); default = whole years as before")
    a = ap.parse_args()
    global RECENT_DAYS
    RECENT_DAYS = a.recent_days
    token = os.environ.get("ENTSOE_TOKEN")
    if not token:
        print("SKIPPED: set the ENTSOE_TOKEN secret"); return 0
    OUT.mkdir(parents=True, exist_ok=True)
    this = date.today().year
    years = a.years or list(range(FIRST_YEAR, this + 1))
    if RECENT_DAYS:
        y_first = (datetime.now(timezone.utc) - timedelta(days=RECENT_DAYS)).year
        years = [y for y in years if y >= y_first]
    zset = ZONE_SETS[a.zone_set]
    zones = {z: ZONE_SETS["all"][z] for z in (a.zones or zset)}
    for zone, eic in zones.items():
        for part in [p for p in a.parts if p not in YEARLY]:
            for y in years:
                f = OUT / f"{part}_{zone}_{y}.csv"
                if f.exists() and y < this - 1 and not a.force and not RECENT_DAYS:
                    continue
                if part == "unitnames":          # names only: one day per month (cheap; fills unitgen_names_<zone>_<year>)
                    names = {}
                    for m in range(1, 13):
                        d0 = datetime(y, m, 1, tzinfo=timezone.utc)
                        if d0 > datetime.now(timezone.utc):
                            break
                        try:
                            for dom in UNITGEN_DOMAINS.get(zone, [eic]):
                                parse_unitgen(entsoe_api.fetch(token, {"documentType": "A73", "processType": "A16", "in_Domain": dom,
                                                                       "periodStart": ymdhm(d0), "periodEnd": ymdhm(d0 + timedelta(days=1))}), names)
                        except Exception as e:
                            print("  FAILED unitnames", zone, d0.date(), str(e)[:200])
                    store_unitgen_names(zone, y, names)
                    print("unitnames", zone, y, len(names), "units")
                    continue
                if part == "unitgen":
                    names = {}
                    df = collect_unitgen(token, zone, eic, y, names)
                    store_unitgen_names(zone, y, names)
                else:
                    df = collect(token, part, zone, eic, y)
                if f.exists():
                    prev = pd.read_csv(f, index_col="ts_utc", parse_dates=["ts_utc"])
                    new = df
                    df = df.combine_first(prev) if len(df) else prev
                    df.index.name = "ts_utc"
                    if part in ("gen", "gen15") and len(new):
                        n = drop_withdrawn(df, new, prev)
                        if n:
                            print(f"  {part} {zone} {y}: {n} withdrawn implausible value(s) blanked (old values kept in "
                                  "the vintage log)")
                if len(df):
                    df.to_csv(f)
                print(part, zone, y, len(df), "hours,", df.shape[1], "columns")
        if "installed" in a.parts:
            df = installed(token, zone, eic, years)
            if len(df):
                df.to_csv(OUT / f"installed_{zone}.csv")
            print("installed", zone, len(df), "years")
        if "units" in a.parts:
            f = OUT / f"units_{zone}.csv"
            stored = set(pd.read_csv(f, usecols=["year"]).year) if f.exists() else set()
            uy = sorted(set(y for y in years if y >= this - 1 or y not in stored or a.force) | {this, this + 1})
            df, ok = units(token, zone, eic, uy)
            df = store_units(zone, df)
            n = df[df.year.isin(ok)].groupby("year").size().to_dict() if len(df) else {}
            print("units", zone, "years asked", uy, "answered", ok, "units per year", n)
    return stale_check(a.parts, zones, this) if this in years else 0


YEARLY = ("installed", "units")       # yearly parts: no per-year files, no freshness check
STALE_HOURS = 72     # realised data appear within hours; 3 days without new rows means the series has stopped
# known source gaps with a backup elsewhere: reported as a warning, not a red run (remove when the source resumes)
KNOWN_STALE = {"gen_DK_1": "ENTSO-E stopped publishing 4 Nov 2026; backup data/energinet (collect_energinet.py)",
               "gen_DK_2": "ENTSO-E stopped publishing 4 Nov 2026; backup data/energinet (collect_energinet.py)",
               # gen15 (added 19 Dec 2026) asks the same documents at native resolution: never published for DK
               "gen15_DK_1": "ENTSO-E stopped publishing DK_1 generation 4 Nov 2026 (no 15-min rows ever); backup data/energinet",
               "gen15_DK_2": "ENTSO-E stopped publishing DK_2 generation 4 Nov 2026 (no 15-min rows ever); backup data/energinet"}


def stale_check(parts, zones, this):
    """Fail loudly when a zone's newest row is old (1 Dec 2026: DK_1 generation stopped on 4 Nov unnoticed)."""
    now = pd.Timestamp.now(tz="UTC")
    stale = []
    for zone in zones:
        for part in [p for p in parts if p not in YEARLY and p != "unitnames"]:
            f = OUT / f"{part}_{zone}_{this}.csv"
            last = pd.read_csv(f, usecols=["ts_utc"])["ts_utc"].max() if f.exists() else None
            age = (now - pd.Timestamp(last)).total_seconds() / 3600 if last else None
            if age is None or age > STALE_HOURS:
                if f"{part}_{zone}" in KNOWN_STALE:
                    print(f"::warning::known stale {part}_{zone} (last {last}): {KNOWN_STALE[part + '_' + zone]}")
                else:
                    stale.append(f"{part}_{zone} (last {last})")
    for s in stale:
        print("::error::STALE", s)
    print(f"freshness: {len(stale)} stale series")
    return 1 if stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
