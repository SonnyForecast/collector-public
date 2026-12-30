#!/usr/bin/env python3
"""First-seen times and as-fetched versions of ENTSO-E day-ahead documents for ES and PT, delivery day D = tomorrow
(market day, Europe/Zurich = CET / CEST).

Series:  load            A65 / A01 total load forecast
         solar, wind_on, wind_off   A69 / A01 generation forecast (B16, B19, B18)
         ntc:A>B         A61 / A01 day-ahead transfer capacity, both directions of ES-FR and ES-PT
Appends to data/entsoe/first_seen/<yyyy-mm>.csv.gz one row per value ONLY when a series' D values differ from its last
stored version (new or revised):   fetched_utc, zone, series, target_day, version, ts_utc, mw
fetched_utc is the time each answer was read, so the first fetched_utc bounds the publication time and every version is kept as it was readable then.
--today also asks for D = today (last version before / after delivery starts). Logs print counts and times only.
    python collect_first_seen.py [--today] [--dry-run]
Licence: ENTSO-E A65 / A69 / A61 day-ahead forecasts are on the free re-use list (CC BY 4.0, cite ENTSO-E)."""
import argparse
import gzip
import os
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import entsoe_api as E  # noqa: E402

UTC, CET = timezone.utc, ZoneInfo("Europe/Zurich")
OUT = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent)) / "data" / "entsoe" / "first_seen"
COLS = ["fetched_utc", "zone", "series", "target_day", "version", "ts_utc", "mw"]
PSR = {"solar": "B16", "wind_on": "B19", "wind_off": "B18"}
NTC = [("ES", "FR"), ("FR", "ES"), ("ES", "PT"), ("PT", "ES")]


def jobs():
    for z in ("ES", "PT"):
        yield z, "load", dict(documentType="A65", processType="A01", outBiddingZone_Domain=E.EIC[z])
        for s, b in PSR.items():
            yield z, s, dict(documentType="A69", processType="A01", in_Domain=E.EIC[z], psrType=b)
    for a, b in NTC:
        yield "ES", f"ntc:{a}>{b}", {"documentType": "A61", "contract_MarketAgreement.Type": "A01",
                                     "in_Domain": E.EIC[b], "out_Domain": E.EIC[a]}


def native(xml):
    """{time: MW} at the published resolution. These documents are published for the whole day at once, so in an A03
    curve the last value holds to the period end (e.g. solar 0 in the evening)."""
    vals = {}
    for ts in E.children(ET.fromstring(xml), "TimeSeries"):
        for per in E.children(ts, "Period"):
            vals.update(E.period_points(ts, per, full_period=True))
    return vals


def read(token, series, q):
    """(time the answer was read, values) or (time, exception)."""
    try:
        raw = E.fetch(token, q, tries=3)
        t = datetime.now(UTC)
        E.check_units(raw, E.POWER, series)
        return t, native(raw) if raw else {}
    except Exception as ex:
        return datetime.now(UTC), ex


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--today", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    token = os.environ.get("ENTSOE_TOKEN")
    if not token:
        print("SKIPPED: set the ENTSOE_TOKEN secret"); return 0
    now = datetime.now(UTC)
    f = OUT / f"{now:%Y-%m}.csv.gz"
    prev = pd.read_csv(f, dtype={"target_day": str}) if f.exists() else pd.DataFrame(columns=COLS)
    rows, failed, asked = [], 0, 0
    for lead in ((0, 1) if a.today else (1,)):
        d = now.astimezone(CET).date() + timedelta(days=lead)
        t0 = datetime.combine(d, datetime.min.time(), CET).astimezone(UTC)
        t1 = datetime.combine(d + timedelta(days=1), datetime.min.time(), CET).astimezone(UTC)
        per = dict(periodStart=t0.strftime("%Y%m%d%H%M"), periodEnd=t1.strftime("%Y%m%d%H%M"))
        todo = list(jobs())
        with ThreadPoolExecutor(4) as pool:
            answers = list(pool.map(lambda j: read(token, j[1], dict(j[2], **per)), todo))
        for (zone, series, _), (seen, got) in zip(todo, answers):
            asked += 1
            if isinstance(got, Exception):
                print(f"FAILED {zone} {series} {d}: {E._scrub(got)[:120]}"); failed += 1; continue
            # a request can return the whole document: keep the market day only
            got = {t.strftime("%Y-%m-%dT%H:%M:%SZ"): round(v, 1) for t, v in sorted(got.items()) if t0 <= t < t1}
            if not got:
                print(f"{zone} {series} {d}: not published yet"); continue
            old = prev[(prev.zone == zone) & (prev.series == series) & (prev.target_day == str(d))]
            ver = int(old.version.max()) if len(old) else 0
            if ver:
                last = old[old.version == ver]
                if dict(zip(last.ts_utc, last.mw.round(1))) == got:
                    print(f"{zone} {series} {d}: unchanged (version {ver}, {len(got)} points)"); continue
            print(f"{zone} {series} {d}: version {ver + 1}, {len(got)} points")
            rows += [(seen.strftime("%Y-%m-%dT%H:%M:%SZ"), zone, series, str(d), ver + 1, t, v) for t, v in got.items()]
    if rows and not a.dry_run:
        OUT.mkdir(parents=True, exist_ok=True)
        new = pd.DataFrame(rows, columns=COLS)
        out = pd.concat([prev, new], ignore_index=True) if len(prev) else new
        with gzip.open(f, "wt") as fh:
            out.to_csv(fh, index=False)
        print(f"stored {len(rows)} rows; file {len(out)} rows")
    return 1 if failed > asked / 2 else 0


if __name__ == "__main__":
    sys.exit(main())
