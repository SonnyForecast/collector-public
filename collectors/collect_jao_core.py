#!/usr/bin/env python3
"""JAO Core day-ahead flow-based market coupling data (Multizone chat, 2 Dec 2026).

Source: JAO publication tool, Core region, day-ahead (https://publicationtool.jao.eu/core/api/data/<endpoint>,
public, no token). Since 11 Mar 2026 Swissgrid takes part in the Core day-ahead capacity calculation ("DA CH
consideration"): the flow-based parameters carry a PTDF for CH (`ptdf_CH`) on every CNEC.

Writes one file per endpoint and CET delivery day into HPFC-data (env DATA_ROOT):
    data/jao/core/<part>/<year>/<YYYY-MM-DD>.csv.gz
Parts (all on by default, `--parts` to choose):
    maxNetPos      min / max net position per Core hub and hour (flow-based domain summary)       ~1 KB/day
    maxExchanges   max bilateral exchange per Core border and hour                                   ~10 KB/day
    lta            long-term allocations per border and hour                                         ~2 KB/day
    netPos         Core net positions after the auction (MTU 15 min from Oct 2025)                   ~10 KB/day
    shadowPrices   active constraints after the auction (CNEC, shadow price, RAM, PTDFs)             ~20 KB/day
    initialPresolved / finalPresolved
                   initial / final flow-based parameters, presolved (non-redundant) CNECs only:
                   ~150 of ~21,000 CNECs per hour; numeric columns + ids, no free text               ~0.3 MB/day each
                   Stored from --presolved-from (default 2026-03-11, CH go-live) to keep the data repo small.
Plus data/jao/core/publication_log.csv: delivery day, part, the API's lastModifiedOn (publication / last change time,
UTC) and the fetch time. Use lastModifiedOn for point-in-time rules. Measured 30 Nov – 2 Dec 2026 (probe):
    initial parameters for D ~20:25–22:20 UTC on D−2  -> known at the 07:00 CET issue on D−1
    final parameters for D    ~08:50–09:00 UTC on D−1 -> known at the 10:25 CET issue, not at 07:00
    shadow prices / net positions ~12:08 UTC on D−1  -> after the SDAC auction (lags only)

Other regions (added 7 Dec 2026, Best-inputs thread; default region core = output above unchanged):
    --region nordic   Nordic flow-based (publicationtool.jao.eu/nordic, from 29 Oct 2024): maxNetPos, maxExchanges,
                      netPos, borderFlowSDAC -> data/jao/nordic/<part>/...   (final domain ~08:16 UTC on D-1)
    --region ibwt     Italy-North borders (IBWT, NTC-based): CCR_FinalTtcNtc (final TTC/NTC IT<->AT/CH/FR/SI),
                      DA_atc, CCR_forecasted (vertical load / production / net positions used in the calculation),
                      CCR_allocationConstraint -> data/jao/ibwt/<part>/...    (from 2022)
    Rows without a top-level lastModifiedOn log the latest row lastModifiedOn (empty if none).

Days already stored are skipped unless --force; the last --refresh days (default 3) are always re-fetched.
Logs print counts and dates only (public repo).

    python collect_jao_core.py                          # yesterday .. D+1 (daily run)
    python collect_jao_core.py --start 2022-06-08 --end 2026-12-01 --parts maxNetPos,maxExchanges,lta,netPos,shadowPrices
    python collect_jao_core.py --start 2026-03-11 --end 2026-12-01 --parts initialPresolved,finalPresolved
"""
import argparse
import csv
import gzip
import io
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

BASE = "https://publicationtool.jao.eu/core/api/data/"
DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "jao" / "core"
FIRST_DAY = date(2022, 6, 8)          # first delivery day of Core day-ahead flow-based market coupling
CH_GO_LIVE = date(2026, 3, 11)        # Swissgrid in the Core DA capacity calculation

# part -> (endpoint, paged, presolved filter)
PARTS = {
    "maxNetPos": ("maxNetPos", False, False),
    "maxExchanges": ("maxExchanges", False, False),
    "lta": ("lta", False, False),
    "netPos": ("netPos", False, False),
    "shadowPrices": ("shadowPrices", True, False),
    "initialPresolved": ("initialComputation", True, True),
    "finalPresolved": ("finalComputation", True, True),
}
PRESOLVED_PARTS = {"initialPresolved", "finalPresolved"}
REGIONS = {
    "core": (BASE, OUT, PARTS, FIRST_DAY),
    "nordic": ("https://publicationtool.jao.eu/nordic/api/data/", DATA_HOME / "data" / "jao" / "nordic",
               {"maxNetPos": ("maxNetPos", False, False), "maxExchanges": ("maxExchanges", False, False),
                "netPos": ("netPos", False, False), "borderFlowSDAC": ("borderFlowSDAC", False, False)},
               date(2024, 10, 29)),
    "ibwt": ("https://publicationtool.jao.eu/ibwt/api/data/", DATA_HOME / "data" / "jao" / "ibwt",
             {"finalNtc": ("CCR_FinalTtcNtc", False, False), "daAtc": ("DA_atc", False, False),
              "forecasted": ("CCR_forecasted", False, False),
              "allocationConstraint": ("CCR_allocationConstraint", False, False)},
             date(2022, 1, 1)),
}
# free-text / long columns dropped from the CNEC tables (names kept as short ids where available)
DROP = {"contingencies", "justification", "cneName", "contName", "substationFrom", "substationTo", "cnecName"}

S = requests.Session()
S.headers["User-Agent"] = "collector-public (research data collection)"


def window(d):
    """UTC window of the CET/CEST delivery day d."""
    import zoneinfo
    tz = zoneinfo.ZoneInfo("Europe/Berlin")
    t0 = datetime(d.year, d.month, d.day, tzinfo=tz).astimezone(timezone.utc)
    t1 = datetime.combine(d + timedelta(days=1), datetime.min.time(), tzinfo=tz).astimezone(timezone.utc)
    f = "%Y-%m-%dT%H:%M:%S.000Z"
    return {"FromUtc": t0.strftime(f), "ToUtc": t1.strftime(f)}


def get(endpoint, params, tries=4):
    for i in range(tries):
        try:
            r = S.get(BASE + endpoint, params=params, timeout=300)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (400, 404):
                print(f"  {endpoint}: HTTP {r.status_code}")
                return None
        except requests.RequestException as e:
            print(f"  {endpoint}: {type(e).__name__}, retry {i + 1}")
        time.sleep(5 * (i + 1))
    return None


def fetch_part(part, d):
    endpoint, paged, presolved = PARTS[part]
    p = window(d)
    rows, last_mod = [], None
    if not paged:
        j = get(endpoint, p)
        if j is None:
            return None, None
        rows = j.get("data", [])
        lm = j.get("lastModifiedOn") or max((r.get("lastModifiedOn") or "" for r in rows), default="") or None
        return rows, lm
    skip, take = 0, 100000
    while True:
        q = {**p, "Skip": skip, "Take": take}
        if presolved:
            q["Filter"] = '{"Presolved":true}'
        j = get(endpoint, q)
        if j is None:
            return None, None
        batch = j.get("data", [])
        rows += batch
        last_mod = j.get("lastModifiedOn") or last_mod
        total = j.get("totalRowsWithFilter") or j.get("totalRows") or 0
        skip += take
        if not batch or skip >= total:
            break
    return rows, last_mod


def write_csv_gz(path, rows):
    cols = []
    for r in rows:
        for k in r:
            if k not in DROP and k not in cols:
                cols.append(k)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in cols})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=9) as f:
        f.write(buf.getvalue())
    os.replace(tmp, path)


def log_publication(entries):
    if not entries:
        return
    path = OUT / "publication_log.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with open(path, "a", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        if new:
            w.writerow(["delivery_day", "part", "last_modified_utc", "fetched_utc", "rows"])
        w.writerows(entries)


def main():
    ap = argparse.ArgumentParser()
    today = date.today()
    ap.add_argument("--start", type=date.fromisoformat, default=today - timedelta(days=1))
    ap.add_argument("--end", type=date.fromisoformat, default=today + timedelta(days=1))
    ap.add_argument("--region", default="core", choices=list(REGIONS))
    ap.add_argument("--parts", default="")
    ap.add_argument("--presolved-from", type=date.fromisoformat, default=CH_GO_LIVE)
    ap.add_argument("--refresh", type=int, default=3, help="always re-fetch days within this many days of today")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--max-minutes", type=float, default=330, help="stop cleanly before the job time limit")
    a = ap.parse_args()
    global BASE, OUT, PARTS, FIRST_DAY
    BASE, OUT, PARTS, FIRST_DAY = REGIONS[a.region]
    parts = [x for x in (a.parts or ",".join(PARTS)).split(",") if x]
    bad = [x for x in parts if x not in PARTS]
    if bad:
        sys.exit(f"unknown parts {bad}; choose from {list(PARTS)}")
    t_start = time.time()
    d = max(a.start, FIRST_DAY)
    n_new, n_skip, n_empty, n_fail = 0, 0, 0, 0
    pub = []
    while d <= a.end:
        if (time.time() - t_start) / 60 > a.max_minutes:
            print(f"time limit reached before {d}; rerun to continue")
            break
        for part in parts:
            if part in PRESOLVED_PARTS and d < a.presolved_from:
                continue
            path = OUT / part / str(d.year) / f"{d.isoformat()}.csv.gz"
            recent = abs((d - today).days) <= a.refresh
            if path.exists() and not a.force and not recent:
                n_skip += 1
                continue
            rows, last_mod = fetch_part(part, d)
            if rows is None:
                n_fail += 1
                continue
            if not rows:
                n_empty += 1
                continue
            write_csv_gz(path, rows)
            n_new += 1
            pub.append([d.isoformat(), part, last_mod or "", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        len(rows)])
        if len(pub) >= 200:
            log_publication(pub); pub = []
        d += timedelta(days=1)
    log_publication(pub)
    print(f"JAO {a.region} {a.start}..{a.end} parts {','.join(parts)}: written {n_new}, skipped (stored) {n_skip}, "
          f"empty (not yet published) {n_empty}, failed {n_fail}")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
