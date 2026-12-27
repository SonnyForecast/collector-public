#!/usr/bin/env python3
"""RTE eCO2mix, France national: generation by type, consumption and RTE's own load forecasts (15 min).

Source: ODRE open data portal (odre.opendatasoft.com), Licence Ouverte v2.0 (Etalab), commercial reuse allowed with
attribution. No token. Two datasets, stored apart so a model can tell the first-published value from the revised one:
  eco2mix-national-tr       real-time values ("Données temps réel"), about 25 min behind real time, kept by RTE for
                            the current and previous month -> data/rte/eco2mix_tr_<year>.csv.gz
  eco2mix-national-cons-def consolidated / definitive values from 2012, revised later
                            -> data/rte/eco2mix_def_<year>.csv.gz
Columns: ts_utc (interval start, "YYYY-MM-DDTHH:MM" UTC), the numeric source columns (MW; consommation =
consumption, prevision_j1 / prevision_j = RTE load forecasts made the day before / the same day, nucleaire, gaz,
eolien, solaire, hydraulique, ... as named by RTE), first_seen_utc (time this collector first stored the row; the
real-time file keeps the first value seen, so it is the as-first-published version); real-time file only:
actual_first_seen_utc (first run that saw the actual consumption of that quarter-hour = upper bound of its release time).
This is a backup / research source next to ENTSO-E (France); it does not change any other file.

    python collect_rte_eco2mix.py                    # real-time: last 3 days (first run: all it holds);
                                                     # consolidated: from 62 days before the newest stored
    python collect_rte_eco2mix.py --def-from 2012    # consolidated history from that year
Logs: counts and date ranges only.
"""
import argparse
import io
import os
import sys
import time
from pathlib import Path

import pandas as pd
import requests

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "rte"
BASE = "https://odre.opendatasoft.com/api/explore/v2.1/catalog/datasets/{ds}/exports/csv"
UA = {"User-Agent": "collector-public (open-data collector)"}
TEXT = {"perimetre", "nature", "date", "heure", "date_heure"}
NOW = pd.Timestamp.now(tz="UTC")


def export(ds, start, end):
    """Rows of a dataset with start <= date_heure < end (UTC), numeric columns only."""
    where = f'date_heure>="{start:%Y-%m-%dT%H:%M:%S}Z" and date_heure<"{end:%Y-%m-%dT%H:%M:%S}Z"'
    for i in range(3):
        try:
            r = requests.get(BASE.format(ds=ds), params={"where": where, "delimiter": ","}, headers=UA, timeout=120)
            if r.status_code == 200:
                break
            print(f"{ds}: HTTP {r.status_code}, retry")
        except requests.RequestException as e:
            print(f"{ds}: {type(e).__name__}, retry")
        time.sleep(10 * (i + 1))
    else:
        return None
    d = pd.read_csv(io.StringIO(r.content.decode("utf-8-sig")), low_memory=False)
    if d.empty:
        return d
    d["ts_utc"] = pd.to_datetime(d.date_heure, utc=True)
    num = [c for c in d.columns if c not in TEXT and c != "ts_utc"]
    d = d[["ts_utc"] + num]
    d[num] = d[num].apply(pd.to_numeric, errors="coerce")
    d = d.dropna(subset=[c for c in num if c not in ("prevision_j1", "prevision_j")], how="all")
    return d.drop_duplicates("ts_utc", keep="last").sort_values("ts_utc")


def store(kind, d, keep_first):
    """Upsert into data/rte/eco2mix_<kind>_<year>.csv.gz. keep_first: stored values win (as-first-published)."""
    fs = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
    added = changed = 0
    for y, part in d.groupby(d.ts_utc.dt.year):
        f = OUT / f"eco2mix_{kind}_{y}.csv.gz"
        part = part.assign(ts_utc=part.ts_utc.dt.strftime("%Y-%m-%dT%H:%M"))
        if keep_first:                   # release time of the actual consumption (rows can arrive forecast-only)
            part = part.assign(actual_first_seen_utc=part.consommation.notna().map({True: fs, False: None}))
        if f.exists():
            old = pd.read_csv(f, dtype={"ts_utc": str, "first_seen_utc": str, "actual_first_seen_utc": str})
            new = part[~part.ts_utc.isin(old.ts_utc)].assign(first_seen_utc=fs)
            added += len(new)
            if keep_first:
                # a row first stored before all its quarter-hour values were out: fill only its empty cells
                both = part[part.ts_utc.isin(old.ts_utc)].set_index("ts_utc")
                o = old.set_index("ts_utc")
                o = o.combine_first(both)[o.columns.union(both.columns, sort=False)]
                out = pd.concat([o.reset_index(), new])
            else:
                both = part[part.ts_utc.isin(old.ts_utc)]
                m = both.merge(old, on="ts_utc", how="left", suffixes=("", "_old"))
                num = [c for c in both.columns if c != "ts_utc" and f"{c}_old" in m]
                changed += int((m[num].sub(m[[f"{c}_old" for c in num]].values).abs() > 1e-9).any(axis=1).sum())
                keep = old[~old.ts_utc.isin(part.ts_utc)]
                out = pd.concat([keep, m[list(both.columns) + ["first_seen_utc"]], new])
        else:
            added += len(part)
            out = part.assign(first_seen_utc=fs)
        f.parent.mkdir(parents=True, exist_ok=True)
        out.sort_values("ts_utc").to_csv(f, index=False, compression={"method": "gzip", "mtime": 0})
    return added, changed


def newest(kind):
    fs = sorted(OUT.glob(f"eco2mix_{kind}_*.csv.gz"))
    if not fs:
        return None
    t = pd.read_csv(fs[-1], usecols=["ts_utc"]).ts_utc.max()
    return pd.Timestamp(t, tz="UTC")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--def-from", type=int, default=int(os.environ.get("RTE_DEF_FROM") or 0) or None)
    a = ap.parse_args()
    rc = 0
    end = NOW.floor("D") + pd.Timedelta(days=2)

    # first run: everything the real-time dataset still holds (current and previous month); then the last 3 days
    back = 3 if newest("tr") is not None else 62
    d = export("eco2mix-national-tr", NOW.floor("D") - pd.Timedelta(days=back), end)
    if d is None:
        print("eco2mix real-time: not served, skipped"); rc = 1
    elif len(d):
        n, _ = store("tr", d, keep_first=True)
        print(f"eco2mix real-time: {len(d)} rows {d.ts_utc.min():%Y-%m-%d %H:%M} .. {d.ts_utc.max():%Y-%m-%d %H:%M} UTC, "
              f"{n} new")

    last = newest("def")
    if a.def_from:
        starts = [pd.Timestamp(f"{y}-01-01", tz="UTC") for y in range(a.def_from, NOW.year + 1)]
    else:
        s = (last - pd.Timedelta(days=62)).floor("D") if last is not None else pd.Timestamp(f"{NOW.year}-01-01", tz="UTC")
        starts = [s]
    for s in starts:
        e = min(end, pd.Timestamp(f"{s.year + 1}-01-01", tz="UTC")) if a.def_from else end
        d = export("eco2mix-national-cons-def", s, e)
        if d is None:
            print(f"eco2mix consolidated {s:%Y}: not served, skipped"); rc = 1; continue
        if len(d):
            n, c = store("def", d, keep_first=False)
            print(f"eco2mix consolidated: {len(d)} rows {d.ts_utc.min():%Y-%m-%d} .. {d.ts_utc.max():%Y-%m-%d}, "
                  f"{n} new, {c} revised")
        time.sleep(2)
    return rc


if __name__ == "__main__":
    sys.exit(main())
