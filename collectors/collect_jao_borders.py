#!/usr/bin/env python3
"""JAO daily explicit auctions on the Swiss borders, from JAO's own auction API (Best-inputs thread, 8 Dec 2026).

The ENTSO-E copy (collect_entsoe_borders.py) misses whole direction-days (13 since Oct 2026, e.g. CH-FR 5-6 Dec,
"No matching data" at ENTSO-E). JAO has them, plus the publication times of each auction:
    GET https://api.jao.eu/OWSMP/getauctions?corridor=CH-FR&horizon=Daily&fromdate=YYYY-MM-DD&todate=YYYY-MM-DD
    header AUTH_API_KEY = env JAO_TOKEN (free token, jao.eu/get-token); <= 31 days per call; history from 2016.

Writes into the data repo (env DATA_ROOT):
    data/jao/borders_ch/results_<year>.csv.gz   ts_utc (product start), per direction "A>B_<field>":
        price (auctionPrice, EUR/MWh), alloc (allocatedCapacity, MW), offered (offeredCapacity, MW),
        requested (requestedCapacity, MW), atc (products.atc, MW), bidders / winners (party counts)
    data/jao/borders_ch/auctions_<year>.csv.gz  one row per auction: direction, delivery (Europe/Zurich day),
        bid_gate_closure, provisional_result (= when the result was out; point-in-time rule), last_update, cancelled,
        n_results. Year = delivery year.
Product hours are LOCAL (Europe/Zurich) labels "HH:MM-HH:MM" (checked 8 Dec on 2018 / 2026 DST days); the repeated
autumn hour is marked "*" (2018). They are converted to UTC and checked against the auction's market period.
Direction names as in data/entsoe/borders (CH>DE_LU, FR>CH, ...). Logs print counts and dates only.

    python collect_jao_borders.py                    # daily: deliveries D-1 .. D+1
    python collect_jao_borders.py --first-year 2016  # backfill (complete past years skipped unless --force)

--set gb (GB borders thread, 20 Dec 2026): the GB interconnectors' daily explicit auctions instead, written to
data/jao/borders_gb/ in the same two-file format. JAO names one corridor per cable and direction (getcorridors,
20 Dec 2026): IF1 / IF2 / EL1 (GB-FR), NLL = Nemo (GB-BE), BDL = BritNed (GB-NL), VKL = Viking (GB-DK1); NSL (GB-NO2)
is listed but has no Daily auctions; IE/NI corridors have none either. Columns are "<cable>_A>B_<field>", e.g.
"IF1_GB>FR_price". The auctions carry no currency field; JAO publishes these auction prices in EUR/MWh. Delivery days
are CET days (market period 23:00-23:00 UTC), labels in CET like the Swiss borders. JAO answers HTTP 400 for a
corridor/window without auctions (cable not yet live, BritNed after its move): read as "no auctions", not a failure.
    python collect_jao_borders.py --set gb --first-year 2021"""
import argparse
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

API = "https://api.jao.eu/OWSMP/getauctions"
ZH = ZoneInfo("Europe/Zurich")
DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "jao" / "borders_ch"
NAME = {"CH": "CH", "DE": "DE_LU", "FR": "FR", "IT": "IT", "AT": "AT"}
CORRIDORS = ["CH-DE", "DE-CH", "CH-FR", "FR-CH", "CH-IT", "IT-CH", "CH-AT", "AT-CH"]
# --set gb: JAO corridor codes "<cable>-<A>-<B>"; D1 = DK1
GB_CABLES = ["IF1", "IF2", "EL1", "NLL", "BDL", "VKL"]
GB_OTHER = {"IF1": "FR", "IF2": "FR", "EL1": "FR", "NLL": "BE", "BDL": "NL", "VKL": "D1"}
GB_CORRIDORS = [f"{c}-{a}-{b}" for c in GB_CABLES for a, b in (("GB", GB_OTHER[c]), (GB_OTHER[c], "GB"))]
GB_NAME = {"GB": "GB", "FR": "FR", "BE": "BE", "NL": "NL", "D1": "DK1"}
EMPTY_ON_400 = False   # set by --set gb
RES_FIELDS = {"auctionPrice": "price", "allocatedCapacity": "alloc", "offeredCapacity": "offered",
              "requestedCapacity": "requested"}
PROD_FIELDS = {"atc": "atc", "bidderPartyCount": "bidders", "winnerPartyCount": "winners"}
FAILED, STATS = [], {"ambiguous_dst": 0, "outside_period": 0, "bad_label": 0}


def direction(cor):
    parts = cor.split("-")
    if len(parts) == 3:                      # GB cable corridor, e.g. IF1-GB-FR -> IF1_GB>FR
        c, a, b = parts
        return f"{c}_{GB_NAME[a]}>{GB_NAME[b]}"
    a, b = parts
    return f"{NAME[a]}>{NAME[b]}"


def get(token, cor, d0, d1, tries=5):
    p = {"corridor": cor, "horizon": "Daily", "fromdate": d0.isoformat(), "todate": d1.isoformat()}
    last = ""
    for i in range(tries):
        try:
            r = requests.get(API, headers={"AUTH_API_KEY": token}, params=p, timeout=120)
            if r.status_code == 200:
                return r.json() or []
            if r.status_code == 400 and EMPTY_ON_400:
                return []
            last = f"HTTP {r.status_code}"
        except (requests.RequestException, ValueError) as e:
            last = type(e).__name__
        time.sleep(10 * (i + 1))
    raise RuntimeError(f"JAO {cor} {d0}..{d1}: {last}")


def product_times(auction, labels):
    """UTC start per product label (local Europe/Zurich labels; autumn repeated hour -> fold 1)."""
    start = pd.Timestamp(auction["marketPeriodStart"]).tz_convert("UTC")
    stop = pd.Timestamp(auction["marketPeriodStop"]).tz_convert("UTC")
    day = start.tz_convert(ZH).date()
    seen, out = {}, {}
    for lab in labels:
        m = re.match(r"^(\d{2}):(\d{2})-\d{2}:\d{2}(.*)$", lab or "")
        if not m:
            STATS["bad_label"] += 1
            continue
        hm = (int(m.group(1)), int(m.group(2)))
        marked = m.group(3).strip() != ""
        n = seen.get(hm, 0)
        seen[hm] = n + 1
        fold = 1 if (marked or n > 0) else 0
        if n > 0 and not marked:
            STATS["ambiguous_dst"] += 1
        loc = datetime(day.year, day.month, day.day, hm[0], hm[1], fold=fold, tzinfo=ZH)
        t = pd.Timestamp(loc).tz_convert("UTC")
        if not (start <= t < stop):
            STATS["outside_period"] += 1
            continue
        out[lab] = t
    return out


def parse(auctions, cor):
    rows, meta = {}, []
    dn = direction(cor)
    for a in auctions:
        res = a.get("results") or []
        prods = {p.get("productHour"): p for p in (a.get("products") or [])}
        labels = [r.get("productHour") for r in res] or list(prods)
        times = product_times(a, labels)
        for lab, t in times.items():
            row = rows.setdefault(t, {})
            r = next((x for x in res if x.get("productHour") == lab), {})
            for k, f in RES_FIELDS.items():
                row[f"{dn}_{f}"] = r.get(k)
            p = prods.get(lab, {})
            for k, f in PROD_FIELDS.items():
                row[f"{dn}_{f}"] = p.get(k)
        start = pd.Timestamp(a["marketPeriodStart"]).tz_convert(ZH)
        meta.append({"identification": a.get("identification"), "direction": dn, "delivery": start.date().isoformat(),
                     "bid_gate_closure": a.get("bidGateClosure"), "provisional_result": a.get("provisionalAuctionresult"),
                     "last_update": a.get("lastDataUpdate"), "cancelled": a.get("cancelled"), "n_results": len(res)})
    return rows, meta


def windows(d0, d1):
    s = d0
    while s < d1:
        e = min(d1, s + timedelta(days=30))
        yield s, e
        s = e


def merge_write(rows, meta):
    OUT.mkdir(parents=True, exist_ok=True)
    if rows:
        new = pd.DataFrame.from_dict(rows, orient="index").sort_index()
        new.index.name = "ts_utc"
        for y, part in new.groupby(new.index.year):
            f = OUT / f"results_{y}.csv.gz"
            old = pd.read_csv(f, index_col="ts_utc", parse_dates=["ts_utc"]) if f.exists() else None
            d = part if old is None else part.combine_first(old)
            d = d[sorted(d.columns)].sort_index()
            d.to_csv(f, compression={"method": "gzip", "mtime": 0}, float_format="%.6g")
            print(f"results {y}: {len(part)} product rows in, file {len(d)} rows x {d.shape[1]} columns", flush=True)
    if meta:
        m = pd.DataFrame(meta).dropna(subset=["identification"])
        for y, part in m.groupby(m["delivery"].str[:4]):
            f = OUT / f"auctions_{y}.csv.gz"
            old = pd.read_csv(f) if f.exists() else None
            d = part if old is None else pd.concat([old, part])
            d = d.drop_duplicates("identification", keep="last").sort_values(["delivery", "direction"])
            d.to_csv(f, index=False, compression={"method": "gzip", "mtime": 0})
            print(f"auctions {y}: {len(part)} in, file {len(d)} auctions", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--first-year", type=int, default=None)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--set", choices=["ch", "gb"], default="ch", help="ch = Swiss borders (default), gb = GB cables")
    args = ap.parse_args()
    global OUT, EMPTY_ON_400
    corridors = CORRIDORS
    if args.set == "gb":
        OUT, EMPTY_ON_400, corridors = DATA_HOME / "data" / "jao" / "borders_gb", True, GB_CORRIDORS
    token = os.environ.get("JAO_TOKEN", "")
    if not token:
        print("JAO_TOKEN not set: skipped")
        return 0
    today = datetime.now(ZH).date()
    if args.first_year:
        spans = []
        for y in range(args.first_year, today.year + 1):
            f = OUT / f"auctions_{y}.csv.gz"
            if args.set == "gb":         # cables come and go: a past year is complete when 31 Dec is stored
                done = f.exists() and (pd.read_csv(f)["delivery"] >= f"{y}-12-31").any()
            else:
                done = f.exists() and len(pd.read_csv(f)) >= 8 * 360
            if not args.force and y < today.year and done:
                print(f"{y}: stored, skipped")
                continue
            spans.append((date(y, 1, 1), min(date(y + 1, 1, 1), today + timedelta(days=2))))
    else:
        spans = [(today - timedelta(days=1), today + timedelta(days=2))]
    rows, meta = {}, []
    for d0, d1 in spans:
        for cor in corridors:
            for s, e in windows(d0, d1):
                try:
                    # fromdate/todate select auctions by their bidding day (D-1): shift one day back
                    r, m = parse(get(token, cor, s - timedelta(days=1), e - timedelta(days=1)), cor)
                except Exception as ex:
                    print(f"  FAILED {cor} {s}: {str(ex)[:120]}", flush=True)
                    FAILED.append(f"{cor} {s}")
                    continue
                for t, v in r.items():
                    rows.setdefault(t, {}).update(v)
                meta += m
        merge_write(rows, meta)          # write per span (year) so a long backfill keeps progress
        rows, meta = {}, []
    print(f"JAO borders ({args.set}): checks {STATS}, failed {len(FAILED)}", flush=True)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
