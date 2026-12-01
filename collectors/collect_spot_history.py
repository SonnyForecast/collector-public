#!/usr/bin/env python3
"""SUPERSEDED (1 Dec 2026): the 2015–2018 year files now come from Energy-Charts / SMARD (CC BY 4.0) via
`collect_energy_charts.py spot_history`. Do not rerun this for the core zones. Known issues found in the comparison:
ENTSO-E A44 has days with a duplicated / shifted hour (CH 2015: 12 days; CH May–Oct 2017: one-hour shift), and after
the Oct 2018 split this parser merged the two DE-LU auctions (SDAC and EXAA) into one series (DE-LU Oct–Dec 2018).
Kept for reference only.

Day-ahead prices before the Energy-Charts year cache (2015–2018) for CH, DE-LU, FR, IT-North, AT, from ENTSO-E
(A44, secret ENTSOE_TOKEN), written in the Energy-Charts year-file format so the spot loaders read them unchanged:

    data/energy_charts/spot_years/<bzn>_<year>.json   {"unix_seconds": [...], "price": [...], "source": "..."}
    year = local (Europe/Zurich) calendar year, hourly interval starts, EUR/MWh

Germany and Austria were one bidding zone (DE-AT-LU) until delivery 30 Sep 2018; the split took effect for delivery
1 Oct 2018 (00:00 CET). Before that, the DE-LU and AT files carry the joint DE-AT-LU price (identical in both files);
`source` says so. Years already stored are skipped unless --force (2019+ belong to the Energy-Charts collector).

    python collect_spot_history.py                     # 2015..2018
    python collect_spot_history.py 2017 2018 --force
"""
import json
import os
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import entsoe_api  # noqa: E402

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "energy_charts" / "spot_years"
TZ = "Europe/Zurich"
SPLIT = pd.Timestamp("2018-10-01 00:00", tz="Europe/Berlin")          # first delivery hour of the DE-LU / AT split
DE_AT_LU = "10Y1001A1001A63L"
ZONES = {"CH": "10YCH-SWISSGRIDZ", "FR": "10YFR-RTE------C", "IT-North": "10Y1001A1001A73I",
         "DE-LU": "10Y1001A1001A82H", "AT": "10YAT-APG------L"}


def parse_price(xml_bytes) -> pd.Series:
    if not xml_bytes:
        return pd.Series(dtype=float)
    root = ET.fromstring(xml_bytes)
    vals = {}
    for ts in entsoe_api.children(root, "TimeSeries"):
        for per in entsoe_api.children(ts, "Period"):
            start = pd.Timestamp(entsoe_api.find(per, "start").text)
            step = pd.Timedelta(minutes=int(entsoe_api.find(per, "resolution").text[2:-1]))
            pts = sorted((int(entsoe_api.find(p, "position").text), float(entsoe_api.find(p, "price.amount").text))
                         for p in entsoe_api.children(per, "Point"))
            end = pd.Timestamp(entsoe_api.find(per, "end").text)
            for k, (pos, v) in enumerate(pts):        # curve A03: a missing position repeats the previous price
                nxt = pts[k + 1][0] if k + 1 < len(pts) else int((end - start) / step) + 1
                for q in range(pos, nxt):
                    vals[start + (q - 1) * step] = v
    s = pd.Series(vals, dtype=float).sort_index()
    return s.resample("1h").mean().dropna() if len(s) else s


def fetch(token, eic, t0, t1):
    parts = []
    inner = pd.date_range(t0.normalize() + pd.offsets.MonthBegin(0), t1, freq="MS", tz="UTC")   # 00:00 UTC
    bounds = sorted({t0, t1, *[b for b in inner if t0 < b < t1]})
    for m0, m1 in zip(bounds[:-1], bounds[1:]):                                   # monthly requests
        raw = entsoe_api.fetch(token, {"documentType": "A44", "in_Domain": eic, "out_Domain": eic,
                                       "periodStart": m0.strftime("%Y%m%d%H%M"), "periodEnd": m1.strftime("%Y%m%d%H%M")})
        parts.append(parse_price(raw))
        time.sleep(0.5)
    s = pd.concat([p for p in parts if len(p)]) if any(len(p) for p in parts) else pd.Series(dtype=float)
    return s[~s.index.duplicated(keep="last")].sort_index()


def year(token, bzn, y):
    t0 = pd.Timestamp(f"{y}-01-01", tz=TZ).tz_convert("UTC")
    t1 = pd.Timestamp(f"{y + 1}-01-01", tz=TZ).tz_convert("UTC")
    src = "ENTSO-E Transparency Platform, day-ahead prices (A44)"
    if bzn in ("DE-LU", "AT") and t0 < SPLIT:
        a = fetch(token, DE_AT_LU, t0, min(t1, SPLIT.tz_convert("UTC")))
        b = fetch(token, ZONES[bzn], SPLIT.tz_convert("UTC"), t1) if t1 > SPLIT else pd.Series(dtype=float)
        s = pd.concat([a[a.index < SPLIT], b[b.index >= SPLIT]]) if len(b) else a[a.index < SPLIT]
        src += f"; before delivery 2018-10-01 the joint DE-AT-LU zone ({DE_AT_LU}) price"
    else:
        s = fetch(token, ZONES[bzn], t0, t1)
    s = s[(s.index >= t0) & (s.index < t1)]
    return s, src


def main(argv):
    token = os.environ.get("ENTSOE_TOKEN")
    if not token:
        print("SKIPPED: set the ENTSOE_TOKEN secret"); return 0
    years = [int(a) for a in argv if a.isdigit()] or list(range(2015, 2019))
    OUT.mkdir(parents=True, exist_ok=True)
    rc = 0
    for bzn in ZONES:
        for y in years:
            f = OUT / f"{bzn}_{y}.json"
            if f.exists() and "--force" not in argv:
                print("spot", bzn, y, "stored, skipped"); continue
            try:
                s, src = year(token, bzn, y)
            except Exception as e:
                print("FAILED", bzn, y, str(e)[:200]); rc = 1; continue
            hours = int((pd.Timestamp(f"{y + 1}-01-01", tz=TZ) - pd.Timestamp(f"{y}-01-01", tz=TZ)) / pd.Timedelta("1h"))
            if len(s) < 0.95 * hours:
                print(f"FAILED {bzn} {y}: only {len(s)} of {hours} hours, not written"); rc = 1; continue
            f.write_text(json.dumps({"unix_seconds": [int(t.timestamp()) for t in s.index],
                                     "price": [round(float(v), 2) for v in s.values], "source": src}), encoding="utf-8")
            print(f"spot {bzn} {y}: {len(s)} of {hours} hours, mean {s.mean():.2f}, min {s.min():.2f}, max {s.max():.2f}")
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
