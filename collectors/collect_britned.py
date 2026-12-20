#!/usr/bin/env python3
"""BritNed (GB-NL) daily explicit capacity auctions from BritNed's own platform Empire (BritNed thread, 20 Dec 2026).

BritNed left JAO on 18 Sep 2023 (collect_jao_borders.py --set gb has BDL up to then). From the delivery day
21 Sep 2023 its day-ahead explicit auctions run on Empire, whose public API needs no login:
    GET https://api.empire.britned.com/v1/public/allocated-auctions?timescales=DAY_AHEAD&sortBy=DELIVERY_PERIOD_START_ASC
        &limit=100&offset=N                      list of auctions (one per direction and delivery day)
    GET .../auctions/day-ahead/<id>              status, process times (bidding close, provisional / final results),
                                                 per-MTU atc and offered capacity (finalOc)
    GET .../auctions/day-ahead-or-intra-day/<id>/results   per-MTU marginal price, requested / allocated capacity,
                                                 participant and bid counts
Capacities come in kW and are stored in MW. The API has no currency field: the prices are taken as EUR/MWh, the unit
BritNed used on JAO before the move. Bidding closes 09:10 Zurich (08:10 UTC in winter), provisional results 09:15,
final 09:45. Delivery days are CET days, MTUs are hourly, timestamps in the API are UTC.

Writes into the data repo (env DATA_ROOT), the same two-file format and column names as data/jao/borders_gb/
(so BDL_GB>NL_price continues the JAO series after 18 Sep 2023):
    data/britned/results_<year>.csv.gz   ts_utc (MTU start), per direction "BDL_A>B_<field>": price (EUR/MWh),
        alloc (MW), offered (final offered capacity, MW), requested (MW), atc (MW), bidders / winners (participant
        counts), bids (bid count)
    data/britned/auctions_<year>.csv.gz  one row per auction: identification, direction, delivery (Europe/Zurich day),
        bid_gate_closure, provisional_result (= when the result was out; point-in-time rule), last_update (final
        results time), cancelled, n_results, status. Year = delivery year.
The site states "All rights reserved" and no reuse licence: research use only (licence-emails doc).
Logs print counts and dates only.

    python collect_britned.py                 # daily: deliveries from D-2 on (newest list page)
    python collect_britned.py --backfill      # every auction since 21 Sep 2023 not yet stored with final results"""
import argparse
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

import collect_jao_borders as jao   # merge_write: same file format as data/jao/borders_*

API = "https://api.empire.britned.com/v1/public"
ZH = ZoneInfo("Europe/Zurich")
DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "britned"
NAME = {"GB_NL": "BDL_GB>NL", "NL_GB": "BDL_NL>GB"}
RES_FIELDS = {"marginalPrice": "price", "allocatedTrs": "alloc", "requestedCapacity": "requested",
              "participantCount": "bidders", "successfulParticipantCount": "winners", "bidCount": "bids"}
SPEC_FIELDS = {"finalOc": "offered", "atc": "atc"}
KW = {"alloc", "requested", "offered", "atc"}            # kW in the API -> MW
FAILED = []
S = requests.Session()


def get(path, params=None, tries=5):
    last = ""
    for i in range(tries):
        try:
            r = S.get(f"{API}/{path}", params=params, timeout=60)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 404:
                return None
            last = f"HTTP {r.status_code}"
        except (requests.RequestException, ValueError) as e:
            last = type(e).__name__
        time.sleep(5 * (i + 1))
    raise RuntimeError(last)


def list_auctions(newest_only):
    """All day-ahead auctions (oldest first), or only the newest page (20 auctions = ~10 delivery days)."""
    if newest_only:
        j = get("allocated-auctions", {"timescales": "DAY_AHEAD", "sortBy": "DELIVERY_PERIOD_START_DESC",
                                       "limit": 20, "offset": 0})
        return list(reversed(j["entries"]))
    out, off = [], 0
    while True:
        j = get("allocated-auctions", {"timescales": "DAY_AHEAD", "sortBy": "DELIVERY_PERIOD_START_ASC",
                                       "limit": 100, "offset": off})
        out += j["entries"]
        off += 100
        if off >= j["totalCount"] or not j["entries"]:
            return out


def num(v, field):
    if v is None or v == -1:
        return None
    return v / 1000 if field in KW else v


def fetch(a):
    """(rows {ts_utc: {col: value}}, meta row) for one auction; rows empty while results are not out."""
    dn = NAME.get(a.get("borderDirection"))
    if dn is None:
        raise RuntimeError(f"unknown direction {a.get('borderDirection')}")
    spec = get(f"auctions/day-ahead/{a['id']}") or {}
    steps = spec.get("processSteps") or {}
    status = spec.get("status")
    res = None
    if steps.get("provisionalResultsPublish") and status != "CANCELLED":
        res = get(f"auctions/day-ahead-or-intra-day/{a['id']}/results")
    rows = {}
    for m in (res or {}).get("mtus") or []:
        row = rows.setdefault(pd.Timestamp(m["mtu"]).tz_convert("UTC"), {})
        for k, f in RES_FIELDS.items():
            row[f"{dn}_{f}"] = num(m.get(k), f)
    if rows:   # offered / atc only with results, so a row never exists without a price
        for m in spec.get("mtus") or []:
            t = pd.Timestamp(m["mtu"]).tz_convert("UTC")
            if t in rows:
                for k, f in SPEC_FIELDS.items():
                    rows[t][f"{dn}_{f}"] = num(m.get(k), f)
    start = pd.Timestamp(a["deliveryPeriod"]["fromMtuStart"]).tz_convert(ZH)
    meta = {"identification": a.get("displayId"), "direction": dn, "delivery": start.date().isoformat(),
            "bid_gate_closure": steps.get("biddingClose"), "provisional_result": steps.get("provisionalResultsPublish"),
            "last_update": steps.get("finalResultsPublish"), "cancelled": status == "CANCELLED",
            "n_results": len(rows), "status": status}
    return rows, meta


def stored_final():
    """Auction ids already stored with final results (backfill skips them)."""
    done = set()
    for f in OUT.glob("auctions_*.csv.gz"):
        d = pd.read_csv(f)
        ok = (d["status"] == "FINAL_RESULTS_PUBLISHED") & ((d["n_results"] > 0) | d["cancelled"].astype(bool))
        done |= set(d.loc[ok, "identification"])
    return done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", action="store_true", help="every auction since 21 Sep 2023 not yet stored")
    ap.add_argument("--force", action="store_true", help="with --backfill: re-fetch stored auctions too")
    args = ap.parse_args()
    jao.OUT = OUT
    auctions = list_auctions(newest_only=not args.backfill)
    today = datetime.now(ZH).date()
    if args.backfill:
        done = set() if args.force else stored_final()
        todo = [a for a in auctions if a.get("displayId") not in done]
    else:
        first = (today - timedelta(days=2)).isoformat()
        todo = [a for a in auctions
                if pd.Timestamp(a["deliveryPeriod"]["fromMtuStart"]).tz_convert(ZH).date().isoformat() >= first]
    print(f"BritNed: {len(auctions)} auctions listed, {len(todo)} to fetch", flush=True)
    rows, meta = {}, []
    for k, a in enumerate(todo, 1):
        try:
            r, m = fetch(a)
        except Exception as ex:
            print(f"  FAILED {a.get('displayId')}: {str(ex)[:80]}", flush=True)
            FAILED.append(a.get("displayId"))
            continue
        for t, v in r.items():
            rows.setdefault(t, {}).update(v)
        meta.append(m)
        if k % 200 == 0 or k == len(todo):     # write in chunks so a long backfill keeps progress
            jao.merge_write(rows, meta)
            rows, meta = {}, []
        time.sleep(0.1)
    if rows or meta:
        jao.merge_write(rows, meta)
    print(f"BritNed: failed {len(FAILED)}", flush=True)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
