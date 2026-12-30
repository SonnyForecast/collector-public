#!/usr/bin/env python3
"""First-seen times and as-fetched versions of the TSO day-ahead load forecasts (ENTSO-E A65 / A01) for delivery day
D = tomorrow (Europe/Zurich), zones CH, DE_LU, FR (= RTE's forecast), AT, IT_NORTH (9 Dec 2026: when are the TSO load
forecasts available?).

Each run fetches D's forecast and appends to data/entsoe/loadfc_seen/<yyyy-mm>.csv.gz one row per quarter-hour /
hour value ONLY when that zone's D forecast differs from the last stored version (new or revised):
    fetched_utc, zone, target_day, version (1, 2, ...), ts_utc, mw
so the first fetched_utc per (zone, target_day) is an upper bound of the publication time, and later versions keep
what a forecaster could have read at each time (point-in-time). GitHub cron starts late at times: the bound
is loose by the start delay (logged). Logs print counts and times only.
    python collect_loadfc_seen.py            # D = tomorrow
    python collect_loadfc_seen.py --dry-run  # fetch, print counts, write nothing
    python collect_loadfc_seen.py --more-zones  # also PL, CZ, DK_1, DK_2, BE, NL, ES, PT
    python collect_loadfc_seen.py --actuals [--more-types] [--dry-run]   # first-seen log of ENTSO-E actuals (see actuals())
Licence: ENTSO-E load forecast is on the free re-use list (CC BY 4.0)."""
import argparse
import gzip
import hashlib
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import entsoe_api as E  # noqa: E402

UTC = timezone.utc
ZH = ZoneInfo("Europe/Zurich")
DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "entsoe" / "loadfc_seen"
ZONES = {"CH": "10YCH-SWISSGRIDZ", "DE_LU": "10Y1001A1001A82H", "FR": "10YFR-RTE------C",
         "AT": "10YAT-APG------L", "IT_NORTH": "10Y1001A1001A73I"}
# --more-zones (27 Dec 2026): also these zones; without it the output is unchanged
ZONES_MORE = {"PL": "10YPL-AREA-----S", "CZ": "10YCZ-CEPS-----N", "DK_1": "10YDK-1--------W", "DK_2": "10YDK-2--------M",
              "BE": "10YBE----------2", "NL": "10YNL----------L",   # BE, NL added 28 Dec 2026
              "ES": "10YES-REE------0", "PT": "10YPT-REN------W"}   # ES, PT added 30 Dec 2026


def native(xml):
    """Native-resolution points (not hourly means), so a revision of one quarter-hour is seen."""
    import xml.etree.ElementTree as ET
    vals = {}
    root = ET.fromstring(xml)
    for ts in E.children(root, "TimeSeries"):
        for per in E.children(ts, "Period"):
            for t, v in E.period_points(ts, per):
                vals[t] = v
    return pd.Series(vals, dtype=float).sort_index()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--more-zones", action="store_true", help="also log PL, CZ, DK_1, DK_2")
    args = ap.parse_args()
    zones = dict(ZONES, **ZONES_MORE) if args.more_zones else ZONES
    token = os.environ.get("ENTSOE_TOKEN")
    if not token:
        print("SKIPPED: set the ENTSOE_TOKEN secret"); return 0
    now = datetime.now(UTC)
    d = now.astimezone(ZH).date() + timedelta(days=1)
    t0 = datetime.combine(d, datetime.min.time(), ZH).astimezone(UTC)
    t1 = datetime.combine(d + timedelta(days=1), datetime.min.time(), ZH).astimezone(UTC)
    f = OUT / f"{now:%Y-%m}.csv.gz"
    prev = pd.read_csv(f, dtype={"zone": str, "target_day": str}) if f.exists() else pd.DataFrame(
        columns=["fetched_utc", "zone", "target_day", "version", "ts_utc", "mw"])
    rows, failed = [], 0
    for zone, eic in zones.items():
        try:
            raw = E.fetch(token, {"documentType": "A65", "processType": "A01", "outBiddingZone_Domain": eic,
                                  "periodStart": t0.strftime("%Y%m%d%H%M"), "periodEnd": t1.strftime("%Y%m%d%H%M")})
            E.check_units(raw, E.POWER, f"loadfc {zone}")
            s = native(raw) if raw else pd.Series(dtype=float)
        except Exception as ex:
            print(f"FAILED {zone}: {str(ex)[:120]}"); failed += 1; continue
        if not len(s):
            print(f"{zone} {d}: not published yet"); continue
        sig = hashlib.sha1(s.round(1).to_json(date_format="iso").encode()).hexdigest()
        old = prev[(prev.zone == zone) & (prev.target_day == str(d))]
        ver = int(old.version.max()) if len(old) else 0
        if ver:
            last = old[old.version == ver]
            ls = pd.Series(last.mw.values, index=pd.to_datetime(last.ts_utc, utc=True)).sort_index()
            ls.index.name = None
            if hashlib.sha1(ls.round(1).to_json(date_format="iso").encode()).hexdigest() == sig:
                print(f"{zone} {d}: unchanged (version {ver}, {len(s)} points)"); continue
        print(f"{zone} {d}: version {ver + 1}, {len(s)} points, fetched {now:%H:%M} UTC")
        rows += [{"fetched_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "zone": zone, "target_day": str(d),
                  "version": ver + 1, "ts_utc": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "mw": round(v, 1)}
                 for t, v in s.items()]
    if rows and not args.dry_run:
        OUT.mkdir(parents=True, exist_ok=True)
        out = pd.concat([prev, pd.DataFrame(rows)], ignore_index=True)
        with gzip.open(f, "wt") as fh:
            out.to_csv(fh, index=False)
        print(f"stored {len(rows)} rows; file {len(out)} rows")
    return 1 if failed == len(zones) else 0


# ---- actuals mode (added 22 Dec 2026) -------------------------------------------------------------------------------
# When are ENTSO-E ACTUALS first readable? Every snapshot run (--actuals) asks for the realised load (A65/A16) and the
# solar / wind generation (A75/A16, B16 / B18 / B19) of each zone from 00:00 Zurich of the previous day to now and
# appends the time stamps not seen before to data/entsoe/actuals_seen/<yyyy-mm>.csv.gz:
#     fetched_utc, zone, series (load / solar / wind_on / wind_off; with --more-types also nuclear / hydro_ror /
#     hydro_res), ts_utc
# so the first fetched_utc per (zone, series, ts_utc) bounds the publication time. TIME STAMPS ONLY, no MW values:
# the day's log sits in this public repository's Actions cache between runs, and ENTSO-E actuals are not on the free
# re-use list. Without --actuals the script does exactly what it did before. Logs print counts and times only.
OUT_ACT = DATA_HOME / "data" / "entsoe" / "actuals_seen"
ZONES_ACT = dict(ZONES, NL="10YNL----------L", BE="10YBE----------2", PL="10YPL-AREA-----S", CZ="10YCZ-CEPS-----N",
                 DK_1="10YDK-1--------W", IT_CNOR="10Y1001A1001A70O", IT_CSUD="10Y1001A1001A71M",
                 IT_SUD="10Y1001A1001A788", IT_CALA="10Y1001C--00096J", IT_SICI="10Y1001A1001A75E",
                 IT_SARD="10Y1001A1001A74G")
PSR = {"B16": "solar", "B19": "wind_on", "B18": "wind_off"}
# --more-types (28 Dec 2026): also log nuclear (B14), run-of-river (B11) and reservoir hydro (B12) time stamps.
# Without the flag the output is unchanged.
PSR_MORE = {"B14": "nuclear", "B11": "hydro_ror", "B12": "hydro_res"}
if "--more-types" in sys.argv:
    PSR = dict(PSR, **PSR_MORE)
    ZONES_ACT = dict(ZONES_ACT, ES="10YES-REE------0", PT="10YPT-REN------W")   # added 30 Dec 2026


def gen_by_type(xml):
    """{series: Series} from an A75 document; consumption series (outBiddingZone, e.g. pumping) are left out."""
    import xml.etree.ElementTree as ET
    out = {}
    for ts in E.children(ET.fromstring(xml), "TimeSeries"):
        psr = E.find(ts, "psrType")
        if psr is None or psr.text not in PSR or E.find(ts, "outBiddingZone_Domain.mRID") is not None:
            continue
        vals = {t: v for per in E.children(ts, "Period") for t, v in E.period_points(ts, per)}
        s = out.get(PSR[psr.text], pd.Series(dtype=float))
        out[PSR[psr.text]] = pd.concat([s, pd.Series(vals, dtype=float)]).groupby(level=0).last()
    return out


def actuals(dry_run=False):
    token = os.environ.get("ENTSOE_TOKEN")
    if not token:
        print("SKIPPED: set the ENTSOE_TOKEN secret"); return 0
    now = datetime.now(UTC)
    d0 = now.astimezone(ZH).date() - timedelta(days=1)
    t0 = datetime.combine(d0, datetime.min.time(), ZH).astimezone(UTC)
    t1 = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    f = OUT_ACT / f"{now:%Y-%m}.csv.gz"
    cols = ["fetched_utc", "zone", "series", "ts_utc"]
    prev = pd.read_csv(f, dtype=str) if f.exists() else pd.DataFrame(columns=cols)
    seen = set(zip(prev.zone, prev.series, prev.ts_utc))
    per = {"periodStart": t0.strftime("%Y%m%d%H%M"), "periodEnd": t1.strftime("%Y%m%d%H%M")}
    rows, failed = [], 0
    jobs = [(zone, what, q) for zone, eic in ZONES_ACT.items()
            for what, q in (("load", {"documentType": "A65", "processType": "A16", "outBiddingZone_Domain": eic}),
                            ("gen", {"documentType": "A75", "processType": "A16", "in_Domain": eic}))]

    def one(job):
        zone, what, q = job
        try:
            raw = E.fetch(token, dict(q, **per))
            if not raw:
                return zone, {}, 0
            E.check_units(raw, E.POWER, f"actuals {what} {zone}")
            return zone, ({"load": native(raw)} if what == "load" else gen_by_type(raw)), 0
        except Exception as ex:
            print(f"FAILED {zone} {what}: {str(ex)[:120]}")
            return zone, {}, 1

    # parallel requests (8 at a time, well under the API's rate limit) so the snapshot stays within a few minutes
    by_zone = {z: {} for z in ZONES_ACT}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for zone, part, bad in ex.map(one, jobs):
            by_zone[zone].update(part); failed += bad
    for zone in ZONES_ACT:
        got = by_zone[zone]
        n = 0
        for ser, s in got.items():
            for t in s.dropna().index:
                k = (zone, ser, t.strftime("%Y-%m-%dT%H:%M:%SZ"))
                if k in seen:
                    continue
                rows.append(dict(zip(cols, [now.strftime("%Y-%m-%dT%H:%M:%SZ"), *k]))); n += 1
        newest = {ser: s.index.max().strftime("%H:%M") for ser, s in got.items() if len(s)}
        print(f"{zone}: {n} new time stamps; newest (UTC) {newest}")
    if rows and not dry_run:
        OUT_ACT.mkdir(parents=True, exist_ok=True)
        out = pd.concat([prev, pd.DataFrame(rows)], ignore_index=True)
        with gzip.open(f, "wt") as fh:
            out.to_csv(fh, index=False)
        print(f"stored {len(rows)} rows; file {len(out)} rows")
    return 1 if failed == 2 * len(ZONES_ACT) else 0


if __name__ == "__main__":
    if "--actuals" in sys.argv:
        sys.exit(actuals("--dry-run" in sys.argv))
    sys.exit(main())
