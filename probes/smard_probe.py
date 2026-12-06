#!/usr/bin/env python3
"""SMARD (Bundesnetzagentur, CC BY 4.0) as a backup source for DE inputs (input fallback procedure,
claude/input-fallback-findings.md §3; 6 Dec 2026). For each series: does the API serve it, at which resolution, how far
its newest value reaches (publication time), and how closely it matches the stored ENTSO-E copy in HPFC-data over the
last 14 days (hourly means, same UTC hours). Manual run (live_probe.yml, probe=smard).

Public log: series names, counts, times, relative differences (% of the ENTSO-E mean) and correlations only; never
values, URLs or response bodies.

    DATA_ROOT=<HPFC-data copy> python probes/smard_probe.py
"""
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(os.environ.get("DATA_ROOT", "data-repo"))
E = ROOT / "data" / "entsoe"
BASE = "https://www.smard.de/app/chart_data"
UA = {"User-Agent": "collector-public SMARD probe"}
NOW = datetime.now(timezone.utc)
Y = NOW.year
# name: (SMARD filter id, ENTSO-E file, column)
SERIES = {
    "price_DE_LU":        (4169, E / "europe" / f"price_DE_LU_{Y}.csv", "eur_mwh"),
    "price_CH":           (259, E / "europe" / f"price_CH_{Y}.csv", "eur_mwh"),
    "load_actual":        (410, E / "europe" / f"load_DE_LU_{Y}.csv", "actual_mw"),
    "load_forecast":      ((411, 6000411, 6004359, 122), E / f"load_DE_LU_{Y}.csv", "forecast_mw"),
    "wind_onshore":       (4067, E / "europe" / f"gen_DE_LU_{Y}.csv", "wind_onshore"),
    "wind_offshore":      (1225, E / "europe" / f"gen_DE_LU_{Y}.csv", "wind_offshore"),
    "solar":              (4068, E / "europe" / f"gen_DE_LU_{Y}.csv", "solar"),
    "fc_wind_onshore":    (123, E / "europe" / f"wsfc_DE_LU_{Y}.csv", "wind_onshore"),
    "fc_wind_offshore":   (3791, E / "europe" / f"wsfc_DE_LU_{Y}.csv", "wind_offshore"),
    "fc_solar":           (125, E / "europe" / f"wsfc_DE_LU_{Y}.csv", "solar"),
}
REGIONS = ("DE-LU", "DE")


def get(url):
    r = requests.get(url, headers=UA, timeout=60)
    return r.json() if r.status_code == 200 else None


def smard(fids):
    """Hourly mean series of the last ~3 weeks (UTC), the region and resolution used; None if not served.
    Volume series are energy per interval (MWh per quarter-hour / hour): converted to MW here."""
    for fid in (fids if isinstance(fids, tuple) else (fids,)):
        s, reg, res = _smard(fid)
        if s is not None:
            return s, reg, res, fid
    return None, None, None, None


def _smard(fid):
    for reg in REGIONS:
        for res in ("quarterhour", "hour"):
            idx = get(f"{BASE}/{fid}/{reg}/index_{res}.json")
            if not idx or not idx.get("timestamps"):
                continue
            pts = []
            for ts in sorted(idx["timestamps"])[-4:]:          # weekly files
                j = get(f"{BASE}/{fid}/{reg}/{fid}_{reg}_{res}_{ts}.json")
                pts += (j or {}).get("series", [])
            s = pd.Series({pd.Timestamp(t, unit="ms", tz="UTC"): v for t, v in pts if v is not None}, dtype=float)
            if len(s):
                if fid not in (4169, 259):                        # prices stay EUR/MWh
                    s = s * (4 if res == "quarterhour" else 1)    # MWh per 15 min -> MW
                return s.sort_index(), reg, res
    return None, None, None


def entsoe(f, col):
    if not f.exists():
        return None
    d = pd.read_csv(f, usecols=["ts_utc", col])
    d["ts_utc"] = pd.to_datetime(d.ts_utc, utc=True)
    return d.set_index("ts_utc")[col].dropna()


print(f"SMARD probe {NOW:%Y-%m-%d %H:%M} UTC")
fails = 0
for name, (fid, f, col) in SERIES.items():
    try:
        s, reg, res, fid = smard(fid)
    except Exception as ex:
        print(f"{name}: FAIL - {type(ex).__name__}"); fails += 1; continue
    if s is None:
        print(f"{name}: not served (filter {fid})"); fails += 1; continue
    last = s.index.max()
    msg = f"{name}: filter {fid}, region {reg}, {res}, {len(s)} values, newest {last:%Y-%m-%d %H:%M} UTC ({(last - NOW).total_seconds() / 3600:+.0f} h from now)"
    e = entsoe(f, col)
    if e is not None and len(e):
        a = s.resample("h").mean()
        b = e.resample("h").mean()
        lo = pd.Timestamp(NOW) - pd.Timedelta(days=14)
        j = pd.concat([a.rename("s"), b.rename("e")], axis=1).dropna()
        j = j[j.index >= lo]
        if len(j) > 24:
            scale = j.e.abs().mean() or 1.0
            rel = (j.s - j.e).abs().mean() / scale * 100
            within = ((j.s - j.e).abs() <= 0.02 * scale).mean() * 100
            msg += (f" | vs ENTSO-E: {len(j)} h, mean abs diff {rel:.1f} % of mean, {within:.0f} % of hours within 2 %,"
                    f" r {j.s.corr(j.e):.3f}, ENTSO-E newest {e.index.max():%Y-%m-%d %H:%M} UTC")
        else:
            msg += f" | vs ENTSO-E: only {len(j)} common hours"
    else:
        msg += " | no ENTSO-E file to compare"
    print(msg, flush=True)
print(f"done, {fails} series not served")
