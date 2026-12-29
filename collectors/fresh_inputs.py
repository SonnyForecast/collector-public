#!/usr/bin/env python3
"""On-time inputs: fetch each input straight from its source as soon as it is published,
check it, and only then store it (5 Dec 2026).

Why: the actual load of D−2, EEX settlements / ECMWF ENS were late on some days, because the GitHub collectors start
late and refresh whole years.
This script fetches only the few days needed, so one round takes seconds, and is run in a loop from the publication
time on.

Inputs per issue (D = delivery day):
  0700  load_actual     ENTSO-E A65 realised load, all hours of D−2 (local day), CH DE_LU FR IT_NORTH
        eex_settlements EEX settlements of the last trading day before D−1 (HPFC-data collect_eex.py, 4-day look-back)
        ens_d2          ECMWF ENS 00 UTC run of D−2 in data/weather_fc/history_ens (check only; the ENS collector
                        needs heavy libraries, the caller dispatches it when this is missing)
  1030  load_forecast   ENTSO-E A65 day-ahead load forecast, all hours of D, CH DE_LU IT_NORTH (+ FR)

Quality gate (5 Dec 2026):
  * schema — the source document is compared with the stored expected schema (fresh/schema.json): root type, field
    names, units, time resolution, curve type, business type, zone codes, number of series; for files: column
    names, and for EEX the areas / products present on the newest trade date. Any difference blocks the input and is
    reported ("schema_changed"); nothing adapts silently. --learn adds the schema of a source not yet stored.
  * completeness — every hour of the required local day (23 / 25 hours on DST days), all quarter-hours in 15-min
    documents (incomplete hours are dropped, never stored).
  * values — the data-quality job's checks (checks/dq_check.value_checks: duplicates, grid, resolution change,
    1–3 of 4 quarters, unit shifts, outliers, x2 / x4 spikes, frozen feed, UTC offsets, DST row counts, hour shifts)
    run on the file before and after the merge; a problem that only appears after the merge blocks it and the old
    file is kept (safe fixes only: the next round re-fetches).
  * gross values — a load value in the fetched window outside 0.4–2.5 × the column's 28-day median is blanked (the run
    reads it as missing) and reported ("suspect"); stored hours the source no longer gives as complete are dropped too.
  * load ratio — hours of D−2 with actual / day-ahead forecast load outside 0.8–1.25 (source error seen for CH in
    Nov 2026) are reported as "suspect"; the run's own LOAD_MASK decides what to do with them.

    DATA_ROOT=<HPFC-data copy> ENTSOE_TOKEN=... python fresh_inputs.py --issue 0700 [--day D] [--until 06:30]
        [--every 180] [--status status.json] [--overlay DIR] [--save-overlay DIR] [--learn]

Exit 0 = every input ok (or suspect), 1 = something missing / blocked at the end. This repository is public: the log
shows names, counts, times and states only, never values.
"""
import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("DATA_ROOT", HERE)).resolve()
os.environ["DATA_ROOT"] = str(ROOT)                 # the data-quality modules read it at import
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent / "checks"))
import entsoe_api  # noqa: E402
try:                                              # as-fetched vintages; never a reason to fail
    import vintage  # noqa: E402
except Exception:                                 # pragma: no cover
    vintage = None

TZ, UTC = ZoneInfo("Europe/Zurich"), timezone.utc
SCHEMA_FILE = HERE.parent / "fresh" / "schema.json"
LOAD_ZONES = {"CH": "10YCH-SWISSGRIDZ", "DE_LU": "10Y1001A1001A82H", "FR": "10YFR-RTE------C",
              "IT_NORTH": "10Y1001A1001A73I"}
LOAD_RATIO = (0.8, 1.25)
SUSPECT_HOURS = 6                                   # hours of D−2 outside LOAD_RATIO before a zone is "suspect"
GROSS = (0.4, 2.5)          # a load value outside this multiple of its 28-day median is a gross source error (6 Dec:
                            # ENTSO-E CH actual 20 836 580 MW on 3 Dec 23:00 UTC): blanked in the window the run reads


def now_utc():
    return datetime.now(UTC)


def say(*a):
    print(f"[{datetime.now(TZ):%H:%M:%S}]", *a, flush=True)


def local_day_utc(d: date):
    """[start, end) in UTC of the local (Zurich) day d: 23 / 24 / 25 hours."""
    a = pd.Timestamp(d, tz=TZ).tz_convert("UTC")
    b = pd.Timestamp(d + timedelta(days=1), tz=TZ).tz_convert("UTC")
    return a, b


# ------------------------------------------------------------------------------------------------ schema
def load_schema():
    return json.loads(SCHEMA_FILE.read_text()) if SCHEMA_FILE.exists() else {}


def xml_schema(xml_bytes):
    """Structure of an ENTSO-E document, no values: root type, field names, units, resolutions, curve / business
    types, zone codes and the number of series."""
    import xml.etree.ElementTree as ET
    root = ET.fromstring(xml_bytes)
    loc = entsoe_api.local
    s = {"root": loc(root.tag), "ts_fields": set(), "period_fields": set(), "point_fields": set(), "units": set(),
         "resolution": set(), "curve_type": set(), "business_type": set(), "time_zone": set(), "zones": set()}
    for ts in entsoe_api.children(root, "TimeSeries"):
        for x in ts:
            n = loc(x.tag)
            if n == "Period":
                for y in x:
                    s["period_fields"].add(loc(y.tag))
                    if loc(y.tag) == "resolution":
                        s["resolution"].add(y.text.strip())
                    if loc(y.tag) == "timeInterval":          # time zone of the period bounds (UTC "Z" expected)
                        for z in y:
                            v = z.text.strip()
                            s["time_zone"].add("UTC" if v.endswith("Z") or v.endswith("+00:00") else "offset " + v[16:])
                    if loc(y.tag) == "Point":
                        s["point_fields"].update(loc(z.tag) for z in y)
                continue
            s["ts_fields"].add(n)
            if n.endswith("Unit.name"):
                s["units"].add(f"{n}={x.text.strip()}")
            elif n == "curveType":
                s["curve_type"].add(x.text.strip())
            elif n == "businessType":
                s["business_type"].add(x.text.strip())
            elif n.endswith("Domain.mRID"):
                s["zones"].add(x.text.strip())
    return {k: sorted(v) if isinstance(v, set) else v for k, v in s.items()}


def diff_schema(key, got, schema, learn, learned):
    """List of differences between `got` and the stored schema `key` ([] = same). Unknown key: learned (--learn) or
    reported as "no stored schema"."""
    exp = schema.get(key)
    if exp is None:
        if learn:
            learned[key] = got
            return []
        return [f"{key}: no stored schema (run with --learn once and commit fresh/schema.json)"]
    out = []
    for k in sorted(set(exp) | set(got)):
        a, b = exp.get(k), got.get(k)
        if a == b:
            continue
        if isinstance(a, list) and isinstance(b, list):
            new, gone = sorted(set(b) - set(a)), sorted(set(a) - set(b))
            out.append(f"{key}.{k}: " + "; ".join(x for x in (f"new {new}" if new else "",
                                                             f"missing {gone}" if gone else "") if x))
        else:
            out.append(f"{key}.{k}: expected {a}, got {b}")
    return out


def csv_header(path):
    with open(path, newline="", encoding="utf-8") as f:
        return next(csv.reader(f), [])


# ------------------------------------------------------------------------------------------------ value checks
def problems(path):
    """Data-quality job's value / time checks on one hourly file -> set of (kind, key)."""
    import dq_check
    stem = path.name.split(".")[0]
    try:
        return {(k, key): s for k, key, s in dq_check.value_checks(stem, str(path), "ts_utc", now_utc())}
    except Exception as ex:                          # a check that cannot run is reported, never silently passed
        return {("check_error", stem): repr(ex)[:200]}


def write_checked(path: Path, df: pd.DataFrame, res: dict, tag: str):
    """Write df to path only if it adds no data-quality problem the old file did not have; returns True if written."""
    before = problems(path) if path.exists() else {}
    bak = path.with_suffix(path.suffix + ".bak")
    if path.exists():
        shutil.copy2(path, bak)
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path)
    after = problems(path)
    # load_ratio: a source error, reported as "suspect" by the caller, never a reason to drop the new hours
    new = {k: v for k, v in after.items() if k not in before and k[0] != "load_ratio"}
    if new:
        if bak.exists():
            shutil.move(bak, path)
        else:
            path.unlink()
        res["detail"] += [f"{tag}: {v}" for v in new.values()]
        return False
    bak.unlink(missing_ok=True)
    return True


# ------------------------------------------------------------------------------------------------ ENTSO-E load
def entsoe_load(D: date, issue: str, schema, learn, learned, written):
    """Fetch realised (A16) and day-ahead forecast (A01) load for D−3 .. D per zone, check, merge into
    data/entsoe/load_<zone>_<year>.csv (same format as collect_entsoe_load.py). Returns {input name: result}."""
    tok = os.environ.get("ENTSOE_TOKEN", "").strip()
    need_act = issue == "0700"
    res_a = {"state": "ok", "detail": [], "zones_ok": []}
    res_f = {"state": "ok", "detail": [], "zones_ok": []}
    if not tok:
        for r in (res_a, res_f):
            r.update(state="skipped", detail=["no ENTSOE_TOKEN"])
        return {"load_actual": res_a, "load_forecast": res_f}
    a2, b2 = local_day_utc(D - timedelta(days=2))
    aD, bD = local_day_utc(D)
    start, end = a2 - pd.Timedelta(days=1), bD
    vrows = []                                         # as-fetched vintage rows (collectors/vintage.py), before any fix
    for zone, eic in LOAD_ZONES.items():
        cols, bad, span = {}, [], {}
        for col, proc in (("forecast_mw", "A01"), ("actual_mw", "A16")):
            stop = min(end, pd.Timestamp(now_utc()).floor("h") + pd.Timedelta(hours=1)) if proc == "A16" else end
            span[col] = (start, stop)
            try:
                xml = entsoe_api.fetch(tok, {"documentType": "A65", "processType": proc, "outBiddingZone_Domain": eic,
                                             "periodStart": start.strftime("%Y%m%d%H%M"),
                                             "periodEnd": stop.strftime("%Y%m%d%H%M")}, tries=2)
            except Exception as ex:
                bad.append(f"{zone} {col}: fetch failed {entsoe_api._scrub(ex)[:150]}"); continue
            if not xml:
                cols[col] = pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC")); continue
            d = diff_schema(f"entsoe_A65_{proc}_{zone}", xml_schema(xml), schema, learn, learned)
            try:
                entsoe_api.check_units(xml, entsoe_api.POWER, f"{zone} {col}")
            except ValueError as ex:
                d.append(str(ex))
            if d:
                bad += d; cols[col] = None; continue
            cols[col] = entsoe_api.parse_series(xml, complete_hours=True)
        mine = res_a if need_act else res_f
        if any(c is None for c in cols.values()) or len(cols) < 2:
            mine["detail"] += bad
            mine["state"] = "schema_changed" if any(c is None for c in cols.values()) else "error"
            continue
        new = pd.DataFrame(cols).dropna(how="all").round(1)
        new.index = pd.DatetimeIndex(new.index).tz_convert("UTC")      # stored in UTC whatever the source offset
        new.index.name = "ts_utc"
        ok = True
        for y in sorted(set(new.index.year)):
            f = ROOT / "data" / "entsoe" / f"load_{zone}_{y}.csv"
            part = new[new.index.year == y]
            old = pd.read_csv(f, index_col="ts_utc", parse_dates=["ts_utc"]) if f.exists() else None
            if old is not None and list(old.columns) != ["forecast_mw", "actual_mw"]:
                bad.append(f"{f.name}: stored columns {list(old.columns)} differ from forecast_mw, actual_mw")
                mine["state"] = "schema_changed"; ok = False; continue
            merged = part.reindex(columns=["forecast_mw", "actual_mw"])
            try:                                       # raw values as the source gave them, vs the stored ones
                if vintage is None:
                    raise ImportError("vintage")
                o = None
                if old is not None:
                    o = old.copy()
                    o.index = pd.DatetimeIndex(o.index, tz="UTC") if o.index.tz is None else o.index.tz_convert("UTC")
                    o = o.reindex(index=part.index, columns=["forecast_mw", "actual_mw"])
                vrows.append(vintage.frame_rows(f.relative_to(ROOT).as_posix(), o, merged))
            except Exception as ex:                    # a vintage problem never blocks the live input
                say("vintage rows failed:", type(ex).__name__)
            if old is not None:
                old = old.copy()
                old.index = pd.DatetimeIndex(old.index, tz="UTC") if old.index.tz is None else old.index.tz_convert("UTC")
                for c, (s0, s1) in span.items():         # in the fetched window the source decides, also by absence
                    if new[c].notna().any():               # (an hour it now drops as incomplete is not kept from old)
                        w = (old.index >= s0) & (old.index < s1)
                        gone = int((old.loc[w, c].notna() & part[c].reindex(old.index[w]).isna()).sum())
                        if gone:
                            mine["detail"].append(f"{zone} {c}: {gone} stored hour(s) the source no longer gives "
                                                  f"complete dropped")
                        old.loc[w, c] = float("nan")
                merged = merged.combine_first(old)      # newest source values win in the window (source revisions)
            merged = merged.sort_index(); merged.index.name = "ts_utc"
            for c, (s0, s1) in span.items():             # gross source errors in the window: blank, report
                ref = merged[c][(merged.index >= s0 - pd.Timedelta(days=28)) & (merged.index < s0)].median()
                if not ref > 0:
                    continue
                w = merged[c][(merged.index >= s0) & (merged.index < s1)]
                g = w.index[(w < GROSS[0] * ref) | (w > GROSS[1] * ref)]
                if len(g):
                    merged.loc[g, c] = float("nan")
                    mine["detail"].append(f"{zone} {c}: {len(g)} hour(s) outside {GROSS[0]}-{GROSS[1]} x the 28-day "
                                          f"median blanked (gross source error), first {g[0]:%Y-%m-%d %H:%M} UTC")
                    mine.setdefault("gross_hours", {})[zone] = mine.get("gross_hours", {}).get(zone, []) + \
                        [f"{t:%Y-%m-%d %H:%M}" for t in g]
            if old is not None and merged.equals(old.sort_index()):
                continue
            if write_checked(f, merged, mine, f.name):
                written.add(f.relative_to(ROOT).as_posix())
            else:
                ok = False
        # completeness of what the run needs, on the stored file(s) after the merge
        files = [ROOT / "data" / "entsoe" / f"load_{zone}_{y}.csv" for y in {a2.year, (bD - pd.Timedelta(hours=1)).year,
                                                                               aD.year}]
        st = pd.concat([pd.read_csv(f, index_col="ts_utc", parse_dates=["ts_utc"]) for f in files if f.exists()])
        st = st[~st.index.duplicated(keep="last")]
        h2 = pd.date_range(a2, b2, freq="h", inclusive="left")
        hD = pd.date_range(aD, bD, freq="h", inclusive="left")
        act = st.actual_mw.reindex(h2)
        fc = st.forecast_mw.reindex(hD)
        gross = set(res_a.get("gross_hours", {}).get(zone, [])) | set(res_f.get("gross_hours", {}).get(zone, []))
        if gross:                                       # blanked on purpose: complete, but suspect
            (res_a if need_act else res_f).setdefault("suspect_zones", []).append(zone)
        has_a = act.notna() | act.index.strftime("%Y-%m-%d %H:%M").isin(gross)
        has_f = fc.notna() | fc.index.strftime("%Y-%m-%d %H:%M").isin(gross)
        if has_a.all():
            res_a["zones_ok"].append(zone)
            r = (act / st.forecast_mw.reindex(h2)).dropna()
            n_out = int(((r < LOAD_RATIO[0]) | (r > LOAD_RATIO[1])).sum())
            if n_out >= SUSPECT_HOURS:
                res_a["detail"].append(f"{zone}: {n_out} hours of D-2 with actual/forecast load outside "
                                       f"{LOAD_RATIO[0]}-{LOAD_RATIO[1]} (suspect at the source)")
                res_a.setdefault("suspect_zones", []).append(zone)
        else:
            res_a["detail"].append(f"{zone}: actual load of D-2 has {int(has_a.sum())}/{len(h2)} hours")
        if has_f.all():
            res_f["zones_ok"].append(zone)
        else:
            res_f["detail"].append(f"{zone}: load forecast of D has {int(has_f.sum())}/{len(hD)} hours")
        if not ok or bad:
            mine["detail"] += bad
            mine["blocked"] = True
    try:
        vf = vintage.write_raw(ROOT, "fresh_inputs", vrows, now_utc().replace(microsecond=0)) if vintage else None
        if vf is not None:
            written.add(vf.relative_to(ROOT).as_posix())
            say("vintage:", sum(len(r) for r in vrows), "as-fetched values ->", vf.relative_to(ROOT).as_posix())
    except Exception as ex:
        say("vintage write failed:", type(ex).__name__)
    for r, zones in ((res_a, LOAD_ZONES), (res_f, ["CH", "DE_LU", "IT_NORTH"])):
        if r["state"] in ("schema_changed", "error"):
            continue
        if r.get("blocked"):
            r["state"] = "blocked"
        elif not set(zones) <= set(r["zones_ok"]):
            r["state"] = "missing"
        elif r.get("suspect_zones"):
            r["state"] = "suspect"
    return {"load_actual": res_a, "load_forecast": res_f}


# ------------------------------------------------------------------------------------------------ EEX settlements
def last_trading_day(before: date):
    try:
        sys.path.insert(0, str(ROOT))
        from check_data_health import eex_closed            # HPFC-data: weekends and EEX holidays
    except Exception:
        eex_closed = lambda d: d.weekday() >= 5             # noqa: E731
    d = before
    while True:
        d -= timedelta(days=1)
        if not eex_closed(d):
            return d


def eex_settlements(D: date, schema, learn, learned, written, refetch=False):
    res = {"state": "ok", "detail": []}
    want = last_trading_day(D - timedelta(days=1)).isoformat()
    res["want_trade_date"] = want
    f = ROOT / "data" / "eex" / "settlements.csv"
    script = ROOT / "collect_eex.py"

    def have():
        if not f.exists():
            return False
        with f.open(newline="", encoding="utf-8") as fh:
            return any(r["trade_date"] == want and r["area"] == "CH" for r in csv.DictReader(fh))

    if refetch or not have():
        if not script.exists():
            res.update(state="skipped", detail=["collect_eex.py not in the data copy"]); return res
        bak = f.with_suffix(".csv.bak")
        if f.exists():
            shutil.copy2(f, bak)
        # only the contracts the run reads (CH month / week futures, THE gas, EUA): ~90 requests, ~2 min, instead of
        # the ~15 min of the whole list; the GitHub collector fills the rest later the same way (same file, same keys)
        code = ("import collect_eex as ce\n"
                "full = ce.jobs\n"
                "ce.jobs = lambda today: [j for j in full(today) if (j[2] in ('CH', 'THE') and j[5] in "
                "('Month', 'Week', None)) or j[2] == 'EU']\n"
                "ce.collect(4)\n")
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=900)
        say("eex:", (r.stdout.strip().splitlines() or ["(no output)"])[-1][:200], "exit", r.returncode)
        if not have():
            if bak.exists():
                shutil.move(bak, f)
            res.update(state="missing", detail=[f"no CH settlement for trade date {want} yet"]); return res
        # schema: columns, and the areas / products present on the wanted trade date vs the trade date before
        with f.open(newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        # compare with the last earlier trade date that has CH settlements: on 24 and 31 Dec EEX settles gas only, so
        # that day is not a full trading day (seen 28 Dec 2026)
        dates = sorted({r["trade_date"] for r in rows if r["trade_date"] < want and r["area"] == "CH"})
        prev = dates[-1] if dates else None
        got = {"columns": csv_header(f),
               "area_product": sorted({f"{r['area']}/{r['product']}/{r['maturity_type']}" for r in rows
                                       if r["trade_date"] == want and r["area"] in ("CH", "THE", "EU")
                                       and r["maturity_type"] in ("Month", "Week", "Spot")})}
        d = diff_schema("eex_settlements", {"columns": got["columns"]}, schema, learn, learned)
        if prev:
            before = {f"{r['area']}/{r['product']}/{r['maturity_type']}" for r in rows if r["trade_date"] == prev
                      and r["area"] in ("CH", "THE", "EU") and r["maturity_type"] in ("Month", "Week", "Spot")}
            # THE day-ahead (Spot) is left out of the comparison: a day-ahead traded before a holiday covers the days up
            # to the next trading day, so the first trade date after it has none (28 Dec 2026); the runs read the THE
            # month only
            spot = {x for x in before | set(got["area_product"]) if x.endswith("/Spot")}
            gone = sorted(before - set(got["area_product"]) - spot)
            new = sorted(set(got["area_product"]) - before - spot)
            if gone:
                d.append(f"eex_settlements: products missing on {want} that {prev} had: {gone}")
            if new:
                d.append(f"eex_settlements: new products on {want}: {new}")
        # plausibility: CH base front month vs the trade date before (no values in the log)
        try:
            ch = [r for r in rows if r["area"] == "CH" and r["product"] == "Base" and r["maturity_type"] == "Month"]
            fm = min(r["delivery"] for r in ch if r["trade_date"] == want)
            a = [float(r["settlement"]) for r in ch if r["trade_date"] == want and r["delivery"] == fm]
            b = [float(r["settlement"]) for r in ch if r["trade_date"] == prev and r["delivery"] == fm]
            if a and b and b[0] and abs(a[0] / b[0] - 1) > 0.4:
                d.append(f"eex_settlements: CH base front month moved more than 40 % from {prev} to {want}")
            if a and not (-500 < a[0] < 4000):
                d.append("eex_settlements: CH base front month outside -500..4000 EUR/MWh")
        except (ValueError, KeyError):
            d.append("eex_settlements: CH base front month not readable")
        if d:
            res["detail"] += d
            res["state"] = "schema_changed" if any("columns" in x or "products" in x for x in d) else "blocked"
            if bak.exists():
                shutil.move(bak, f)
            return res
        bak.unlink(missing_ok=True)
        written.add(f.relative_to(ROOT).as_posix())
    return res


# ------------------------------------------------------------------------------------------------ ECMWF ENS (check)
def ens_d2(D: date, schema, learn, learned):
    """The 00 UTC ENS run of D−2 must be in history_ens with all valid hours of D (check only)."""
    res = {"state": "ok", "detail": []}
    base = ROOT / "data" / "weather_fc" / "history_ens"
    files = sorted(base.rglob("*.csv.gz")) if base.exists() else []
    if not files:
        res.update(state="skipped", detail=["no history_ens in the data copy"]); return res
    init = pd.Timestamp(D - timedelta(days=2), tz="UTC")
    aD, bD = local_day_utc(D)
    d, miss, folders = [], 0, sorted({p.parent for p in files})
    for kind in sorted({fo.parent.name for fo in folders}):            # points / regions: one schema each
        hdrs = {tuple(pd.read_csv(sorted(fo.glob("*.csv.gz"))[-1], nrows=0).columns) for fo in folders
                if fo.parent.name == kind}
        if len(hdrs) > 1:
            d.append(f"ens_history_{kind}: {len(hdrs)} different column sets across the folders")
        d += diff_schema(f"ens_history_{kind}", {"columns": sorted(set().union(*hdrs))}, schema, learn, learned)
    if d:
        res.update(state="schema_changed", detail=d); return res
    for fo in folders:                       # the monthly file (init month) of every point / region must hold the run
        fm = fo / f"{init:%Y-%m}.csv.gz"
        if not fm.exists():
            miss += 1; continue
        x = pd.read_csv(fm, usecols=["init_utc", "valid_utc"])
        x["init_utc"] = pd.to_datetime(x.init_utc, utc=True)            # stored as naive UTC strings
        x["valid_utc"] = pd.to_datetime(x.valid_utc, utc=True)
        x = x[x.init_utc == init]
        if not len(x) or x.valid_utc.max() < bD - pd.Timedelta(hours=1):
            miss += 1
    if miss:
        res.update(state="missing", detail=[f"ENS run {init:%Y-%m-%d %H}Z covering D missing in {miss}/{len(folders)} "
                                            f"folders"])
    return res


# ------------------------------------------------------------------------------------------------ driver
NEEDS = {"0700": ["load_actual", "eex_settlements", "ens_d2"], "1030": ["load_forecast"]}
DONE = ("ok", "suspect")


def apply_overlay(overlay: Path):
    """Copy files saved by an earlier round (prep_cron) into ROOT; they were checked before they were saved."""
    n = 0
    for p in overlay.rglob("*"):
        if p.is_file() and p.suffix != ".json":
            dst = ROOT / p.relative_to(overlay)
            if not dst.exists() or p.stat().st_mtime > dst.stat().st_mtime:
                dst.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(p, dst); n += 1
    say("overlay:", n, "file(s) applied")


def one_round(D, issue, todo, schema, learn, learned, written, refetch=False):
    out = {}
    if {"load_actual", "load_forecast"} & set(todo):
        out.update({k: v for k, v in entsoe_load(D, issue, schema, learn, learned, written).items() if k in todo})
    if "eex_settlements" in todo:
        out["eex_settlements"] = eex_settlements(D, schema, learn, learned, written, refetch)
    if "ens_d2" in todo:
        out["ens_d2"] = ens_d2(D, schema, learn, learned)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--issue", choices=list(NEEDS), required=True)
    ap.add_argument("--day", default=None, help="delivery day D (default: tomorrow, Zurich)")
    ap.add_argument("--until", default=None, help="keep polling until this Zurich time (HH:MM); default one round")
    ap.add_argument("--every", type=int, default=180, help="seconds between rounds")
    ap.add_argument("--status", default=None, help="write the status JSON here")
    ap.add_argument("--overlay", default=None, help="apply files saved by an earlier round first")
    ap.add_argument("--save-overlay", default=None, help="copy every file this run wrote here")
    ap.add_argument("--learn", action="store_true", help="store the schema of sources without one (bootstrap)")
    ap.add_argument("--refetch", action="store_true", help="run the EEX collector even if the settlement is stored")
    a = ap.parse_args()
    D = date.fromisoformat(a.day) if a.day else (datetime.now(TZ) + timedelta(days=1)).date()
    schema, learned, written = load_schema(), {}, set()
    if a.overlay and Path(a.overlay).exists():
        apply_overlay(Path(a.overlay))
    stop = None
    if a.until:
        hh, mm = map(int, a.until.split(":"))
        stop = datetime.now(TZ).replace(hour=hh, minute=mm, second=0, microsecond=0)
    status = {"issue": a.issue, "day": str(D), "started_utc": f"{now_utc():%Y-%m-%d %H:%M}", "inputs": {}}
    todo = list(NEEDS[a.issue])
    k = 0
    while True:
        k += 1
        res = one_round(D, a.issue, todo, schema, a.learn, learned, written, a.refetch and k == 1)
        t = f"{now_utc():%Y-%m-%d %H:%M}"
        for name, r in res.items():
            r["checked_utc"] = t
            if r["state"] in DONE:
                r["ok_since_utc"] = t
            prev = status["inputs"].get(name, {})
            r["first_seen_round"] = prev.get("first_seen_round") or (k if r["state"] in DONE else None)
            status["inputs"][name] = r
        say(f"round {k}:", ", ".join(f"{n}={r['state']}" for n, r in status["inputs"].items()))
        for n, r in res.items():
            for x in r["detail"][:6]:
                say(f"  {n}: {x}")
        todo = [n for n in todo if status["inputs"][n]["state"] not in DONE + ("schema_changed", "skipped")]
        if not todo or stop is None or datetime.now(TZ) + timedelta(seconds=a.every) > stop:
            break
        time.sleep(a.every)
    status["finished_utc"] = f"{now_utc():%Y-%m-%d %H:%M}"
    status["written"] = sorted(written)
    if learned:
        status["learned_schema"] = learned
        say("learned schema for", sorted(learned), "- review and commit to fresh/schema.json:")
        print(json.dumps(learned, indent=1, sort_keys=True))
    if a.save_overlay:
        for rel in written:
            dst = Path(a.save_overlay) / rel
            dst.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(ROOT / rel, dst)
    if a.status:
        Path(a.status).parent.mkdir(parents=True, exist_ok=True)
        Path(a.status).write_text(json.dumps(status, indent=1, sort_keys=True))
    bad = [n for n, r in status["inputs"].items() if r["state"] not in DONE]
    say("files written:", len(written))
    say("done:", "all inputs ok" if not bad else f"not ok: {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
