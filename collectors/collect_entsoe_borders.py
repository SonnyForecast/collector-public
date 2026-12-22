#!/usr/bin/env python3
"""Explicit day-ahead capacity auctions on the Swiss borders (Best-inputs thread, 7 Dec 2026; user go 13:45 UTC).

Switzerland is outside SDAC: its borders are allocated in JAO daily explicit auctions (bids close D-1 09:30 CH-DE /
AT-CH, 09:45 CH-FR, 10:00 CH-IT; 15-min MTU from ~2 Sep 2026). The clearing price is the market's expected price
spread across the border for D. JAO's own API needs a token, so this reads the ENTSO-E Transparency copies:
    alloc    A25 / B05, contract A01, explicit (auction.type A02): allocated capacity (MW) and auction price (EUR/MWh)
    offered  A31, contract A01, explicit: offered capacity (MW)
for the 8 directions CH<->DE_LU / FR / IT_NORTH(IT zone EIC as ENTSO-E uses for the CH-IT border) / AT.
Before 1 Oct 2018 the German side is the DE-AT-LU zone.

Writes into the data repo (env DATA_ROOT):
    data/entsoe/borders/<kind>_ch_<year>.csv.gz   ts_utc (interval start), one column per direction "A>B"
                                                  (alloc: "A>B_price", "A>B_mw"; offered: "A>B_mw"), native MTU
    data/entsoe/borders/first_seen.csv            kind, direction, delivery day (Europe/Zurich), first fetch time (UTC)
                                                  at which the day had values -> upper bound of the publication time,
                                                  used for point-in-time rules (only from the first daily run on).
Units are checked (MAW = MW, EUR / MWH); nothing is stored in another unit. Logs print counts and dates only.

    python collect_entsoe_borders.py                       # daily: D-1 .. D+1, both kinds, first-seen log
    python collect_entsoe_borders.py --first-year 2016     # backfill past years (stored past years skipped)
    python collect_entsoe_borders.py --watch STATE.json    # one quick check of the auction results (alloc) for
                                                           # delivery day D+1 (Zurich), directions not seen yet only
                                                           # (entsoe_borders_watch.yml, every 5 min 09:30-10:00 Zurich)
    python collect_entsoe_borders.py --watch STATE.json --apply-only   # re-write the files from STATE (after a reset)
Licence: ENTSO-E Transparency; explicit allocation results are not confirmed on the ENTSO-E free re-use list ->
research use until checked (claude/data-licences.md)."""
import argparse
import gzip
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import xml.etree.ElementTree as ET

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import entsoe_api as E  # noqa: E402

UTC = timezone.utc
ZH = ZoneInfo("Europe/Zurich")
DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "entsoe" / "borders"
EIC = {"CH": "10YCH-SWISSGRIDZ", "DE_LU": "10Y1001A1001A82H", "FR": "10YFR-RTE------C",
       "IT": "10YIT-GRTN-----B", "AT": "10YAT-APG------L"}
DE_AT_LU = "10Y1001A1001A63L"
SPLIT = datetime(2018, 10, 1, tzinfo=UTC)
NEIGH = ("DE_LU", "FR", "IT", "AT")
DIRS = [(a, b) for n in NEIGH for a, b in (("CH", n), (n, "CH"))]
KINDS = {
    "alloc": {"documentType": "A25", "businessType": "B05", "contract_MarketAgreement.Type": "A01"},
    "offered": {"documentType": "A31", "auction.Type": "A02", "contract_MarketAgreement.Type": "A01"},
}
EXPECT = {"quantity_Measure_Unit.name": {"MAW"}, "price_Measure_Unit.name": {"MWH"}, "currency_Unit.name": {"EUR"}}
FAILED = []


def ymdhm(t):
    return t.strftime("%Y%m%d%H%M")


def eic(zone, t0):
    return DE_AT_LU if zone == "DE_LU" and t0 < SPLIT else EIC[zone]


def parse(raw):
    """{ts: (price or None, mw)} from an A25 / A31 document; explicit daily auctions only (auction.type A02)."""
    out = {}
    docs = raw if isinstance(raw, list) else [raw]
    for doc in docs:
        if not doc:
            continue
        E.check_units(doc, EXPECT, "borders")
        root = ET.fromstring(doc)
        for ts in E.children(root, "TimeSeries"):
            at = E.find(ts, "auction.type")
            if at is not None and at.text != "A02":
                continue
            for per in E.children(ts, "Period"):
                q = dict(E.period_points(ts, per, "quantity", full_period=True))
                has_price = any(E.find(p, "price.amount") is not None for p in E.children(per, "Point"))
                pr = dict(E.period_points(ts, per, "price.amount", full_period=True)) if has_price else {}
                for t, v in q.items():
                    out[t] = (pr.get(t), v)
    return out


def fetch(token, kind, a, b, t0, t1):
    p = dict(KINDS[kind], in_Domain=eic(b, t0), out_Domain=eic(a, t0), periodStart=ymdhm(t0), periodEnd=ymdhm(t1))
    return parse(E.fetch(token, p))


def series(token, kind, a, b, t0, t1):
    """One request for the whole window (<= 1 year; split at the DE-AT-LU change); on failure by quarter, then by
    month; a month that still fails is reported (red run)."""
    got = {}
    if t0 < SPLIT < t1:
        return {**series(token, kind, a, b, t0, SPLIT), **series(token, kind, a, b, SPLIT, t1)}
    try:
        got.update(fetch(token, kind, a, b, t0, t1))
        return got
    except Exception as ex:
        print(f"  retry by quarter {kind} {a}>{b} {t0.date()}: {str(ex)[:100]}", flush=True)
    s = t0
    while s < t1:
        e = min(t1, (s.replace(day=1) + timedelta(days=95)).replace(day=1))
        try:
            got.update(fetch(token, kind, a, b, s, e))
        except Exception as ex:
            print(f"  retry by month {kind} {a}>{b} {s.date()}: {str(ex)[:100]}", flush=True)
            m = s
            while m < e:
                m1 = min(e, (m.replace(day=1) + timedelta(days=32)).replace(day=1))
                try:
                    got.update(fetch(token, kind, a, b, m, m1))
                except Exception as ex2:
                    print(f"  FAILED {kind} {a}>{b} {m:%Y-%m}: {str(ex2)[:100]}", flush=True)
                    FAILED.append(f"{kind} {a}>{b} {m:%Y-%m}")
                m = m1
        s = e
    return got


def frame(kind, data):
    cols = {}
    for (a, b), d in data.items():
        if not d:
            continue
        idx = pd.DatetimeIndex(sorted(d))
        cols[f"{a}>{b}_mw"] = pd.Series([d[t][1] for t in idx], idx)
        if kind == "alloc":
            cols[f"{a}>{b}_price"] = pd.Series([d[t][0] for t in idx], idx, dtype=float)
    df = pd.DataFrame(cols).sort_index()
    df.index.name = "ts_utc"
    return df


def store(kind, df):
    for y, part in df.groupby(df.index.year):
        f = OUT / f"{kind}_ch_{y}.csv.gz"
        if f.exists():
            prev = pd.read_csv(f, index_col="ts_utc", parse_dates=["ts_utc"])
            part = part.combine_first(prev)
        part = part.reindex(sorted(part.columns), axis=1).round(2)
        with gzip.open(f, "wt") as fh:
            part.to_csv(fh)
        print(f"{kind} {y}: {len(part)} rows, filled per column min {int(part.notna().sum().min())}", flush=True)


def log_first_seen(kind, data, now, times=None):
    """times: {(a, b): fetch time} per direction (watch mode); default: `now` for all."""
    f = OUT / "first_seen.csv"
    seen = set()
    if f.exists():
        prev = pd.read_csv(f, dtype=str)
        seen = set(zip(prev.kind, prev.direction, prev.delivery))
    rows = []
    for (a, b), d in data.items():
        days = {t.tz_convert(ZH).date().isoformat() for t in d}
        for day in sorted(days):
            if (kind, f"{a}>{b}", day) not in seen:
                t = (times or {}).get((a, b), now)
                rows.append({"kind": kind, "direction": f"{a}>{b}", "delivery": day,
                             "first_seen_utc": t.strftime("%Y-%m-%dT%H:%M:%SZ")})
    if rows:
        pd.DataFrame(rows).to_csv(f, mode="a", header=not f.exists(), index=False)
    print(f"first_seen {kind}: {len(rows)} new (direction, day) entries", flush=True)


def watch(token, state_file, apply_only=False):
    """Early checks of the auction results (22 Dec 2026, "Fix failing collector runs" thread). JAO bids close D-1
    09:30 (CH-DE, AT-CH), 09:45 (CH-FR), 10:00 (CH-IT) Zurich; the daily runs saw the results only at their own, often
    late, start. One call: fetch alloc (A25) for delivery day D+1 for the directions without values yet, all 8 at once
    in parallel, and note the time each answer arrived (upper bound of the publication time). STATE keeps what was
    seen, so a round that could not push (or a reset to the remote after a rebase conflict) is re-applied unchanged
    with --apply-only. Writes alloc_ch_<year>.csv.gz and first_seen.csv like the daily mode (existing rows win)."""
    from concurrent.futures import ThreadPoolExecutor
    day = (datetime.now(UTC).astimezone(ZH) + timedelta(days=1)).date()
    st = {}
    if Path(state_file).exists():
        st = json.loads(Path(state_file).read_text())
    if st.get("day") != day.isoformat():
        st = {"day": day.isoformat(), "seen": {}}
    seen = st["seen"]
    if not apply_only:
        t0 = datetime.combine(day, datetime.min.time(), ZH).astimezone(UTC)
        t1 = datetime.combine(day + timedelta(days=1), datetime.min.time(), ZH).astimezone(UTC)
        todo = [(a, b) for a, b in DIRS if f"{a}>{b}" not in seen]

        def one(ab):
            a, b = ab
            try:
                d = fetch(token, "alloc", a, b, t0, t1)
            except Exception as ex:
                print(f"  FAILED alloc {a}>{b}: {str(ex)[:100]}", flush=True)
                return ab, None, None
            return ab, d, datetime.now(UTC)

        with ThreadPoolExecutor(len(todo) or 1) as ex:
            for (a, b), d, t in ex.map(one, todo):
                if d:
                    seen[f"{a}>{b}"] = {"t": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                        "points": [[k.isoformat(), v[0], v[1]] for k, v in sorted(d.items())]}
        Path(state_file).write_text(json.dumps(st))
    data, times = {}, {}
    for k, v in seen.items():
        a, b = k.split(">")
        data[(a, b)] = {pd.Timestamp(t): (p, q) for t, p, q in v["points"]}
        times[(a, b)] = datetime.strptime(v["t"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    if data:
        OUT.mkdir(parents=True, exist_ok=True)
        store("alloc", frame("alloc", data))
        log_first_seen("alloc", data, datetime.now(UTC), times)
    print(f"watch {day}: {len(seen)}/{len(DIRS)} directions have results", flush=True)
    if len(seen) == len(DIRS):
        print("ALL_SEEN", flush=True)
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--first-year", type=int)
    ap.add_argument("--kinds", default="alloc,offered")
    ap.add_argument("--force", action="store_true", help="re-fetch stored past years")
    ap.add_argument("--watch", metavar="STATE", help="early check of D+1 auction results (see watch())")
    ap.add_argument("--apply-only", action="store_true", help="with --watch: write the files from STATE, no fetch")
    args = ap.parse_args()
    token = os.environ.get("ENTSOE_TOKEN")
    if args.watch and args.apply_only:
        return watch(token, args.watch, apply_only=True)
    if not token:
        print("SKIPPED: set the ENTSOE_TOKEN secret"); return 0
    if args.watch:
        return watch(token, args.watch)
    OUT.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    kinds = args.kinds.split(",")
    if args.first_year:
        this = now.year
        for kind in kinds:
            for y in range(args.first_year, this + 1):
                f = OUT / f"{kind}_ch_{y}.csv.gz"
                if f.exists() and y < this and not args.force:
                    continue
                t0 = datetime(y, 1, 1, tzinfo=UTC) - timedelta(hours=1)
                t1 = min(datetime(y + 1, 1, 1, tzinfo=UTC) - timedelta(hours=1),
                         now.replace(minute=0, second=0, microsecond=0) + timedelta(days=2))
                t = time.time()
                data = {(a, b): series(token, kind, a, b, t0, t1) for a, b in DIRS}
                df = frame(kind, data)
                if len(df):
                    store(kind, df)
                print(f"{kind} {y} done in {time.time() - t:.0f}s", flush=True)
    else:
        today = now.astimezone(ZH).date()
        t0 = datetime.combine(today - timedelta(days=1), datetime.min.time(), ZH).astimezone(UTC)
        t1 = datetime.combine(today + timedelta(days=2), datetime.min.time(), ZH).astimezone(UTC)
        for kind in kinds:
            data = {}
            for a, b in DIRS:
                try:
                    data[(a, b)] = fetch(token, kind, a, b, t0, t1)
                except Exception as ex:
                    print(f"  FAILED {kind} {a}>{b}: {str(ex)[:100]}", flush=True); FAILED.append(f"{kind} {a}>{b}")
            df = frame(kind, data)
            if len(df):
                store(kind, df)
            log_first_seen(kind, data, now)
    if FAILED:
        print(f"::error::{len(FAILED)} windows failed: {FAILED[:20]}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
