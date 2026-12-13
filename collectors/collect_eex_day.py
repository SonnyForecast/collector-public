#!/usr/bin/env python3
"""Archive EEX day futures settlements (public, delayed; EEX keeps each contract only ~45 days) for CH, DE, FR, AT,
IT, Base and Peak -> data/eex/day_futures.csv in the data repo (DATA_ROOT); single-weekend contracts (EEX maturity
type "Weekend", Sat+Sun) of the same areas -> data/eex/weekend_futures.csv (added 28 Nov 2026, delivery = the
Saturday; for crash-depth tests on solar-surplus weekends). One row per (area, product, delivery day,
trade date). Why (25 Nov 2026): the CH day contract for D settled on the evening of D−2 is known at the 07:00 issue on
D−1 and carried the level the members missed on 26 Nov (settled 288, actual 280, ensemble 258); 37-day test in
spot-ensemble CH/results/day_futures_20261125. Personal, non-commercial research use (EEX Market Data Hub).
    python collect_eex_day.py [--days 12]     (first run / after a gap: --days 46)
    python collect_eex_day.py --morning [--check]
--morning (13 Dec 2026, OTC day-ahead thread): pre-auction snapshots of the day contracts delivering in the next
4 days, at ~08:50 / 09:50 / 10:45 Zurich, to see what had traded on D-1 morning (last price, time, volume) before
each CH run. Appended as fetched, never overwritten -> data/eex/day_futures_morning.csv: fetched_utc, slot, contract
keys, first_seen_utc (first fetch that returned this exact row) and the raw EEX row (non-null fields, JSON), so the
field set does not need to be known in advance. --check writes nothing and logs only field names, counts and
minutes since the last trade (public log). Personal, non-commercial research use."""
import argparse
import base64
import csv
import json
import os
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

import requests

API = "https://api.eex-group.com/pub/market-data/table-data"
CAT = "https://api.eex-group.com/pub/customise-widget/filter-data-with-scope"
H = {"User-Agent": "hpfc-data-archiver/0.1 (personal research)", "Referer": "https://www.eex.com/", "Origin": "https://www.eex.com"}
AREAS = ("CH", "DE", "FR", "AT", "IT")
FIELDS = ["area", "product", "delivery", "trade_date", "settlement", "volume_mwh", "open_interest_lots", "short_code"]


def catalogue(s):
    enc = base64.b64encode(json.dumps([dict(commodity="POWER", pricing="F", area="All", product="All",
                                            productSpecific="All", maturityType="All")]).encode()).decode()
    for i in range(5):
        try:
            r = s.post(CAT, params={"data": enc}, data={"data": enc}, timeout=120)
            if r.status_code in (200, 201):
                j = r.json(); ix = {h: k for k, h in enumerate(j["header"])}
                return [{k: row[ix[k]] for k in ix} for row in j["data"]]
        except (requests.RequestException, ValueError):
            pass
        time.sleep(5 * (i + 1))
    raise RuntimeError("EEX catalogue not available")


def deliv_of(c, mtype):
    """Day: delivery day from maturity (yyyymm) + displayDay. Weekend: EEX numbers weekends within the month like the
    weeks (short code ends in n = 1..5, no displayDay); returns the Saturday of the n-th weekend whose Sunday falls in
    the month (the CH week convention). Checked against the Sat/Sun day futures (spot-ensemble
    CH/results/solar_crash_20261128/check_weekend_mapping.py); the raw maturity and n are kept in the file so another
    convention can be re-mapped without a re-download."""
    y, m = int(str(c["maturity"])[:4]), int(str(c["maturity"])[4:6])
    if mtype == "Day":
        return date(y, m, int(c["displayDay"])).isoformat()
    n = int(str(c["shortCode"])[-1])
    first = date(y, m, 1)
    sunday = first + timedelta(days=(6 - first.weekday()) % 7) + timedelta(days=7 * (n - 1))
    if sunday.month != m:
        raise ValueError("no such weekend")
    return (sunday - timedelta(days=1)).isoformat()


FILES = {"Day": "day_futures.csv", "Weekend": "weekend_futures.csv"}
WE_FIELDS = FIELDS + ["maturity", "weekend_n"]


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--days", type=int, default=12)
    ap.add_argument("--morning", action="store_true"); ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    s = requests.Session(); s.headers.update(H)
    full = catalogue(s)
    if a.morning:
        return morning(s, full, a.check)
    for mtype, name in FILES.items():
        collect(s, full, mtype, Path(os.environ.get("DATA_ROOT", ".")) / "data" / "eex" / name, a.days)


def collect(s, full, mtype, out, days):
    out.parent.mkdir(parents=True, exist_ok=True)
    old = {}
    if out.exists():
        with open(out, newline="") as f:
            for r in csv.DictReader(f):
                old[(r["area"], r["product"], r["delivery"], r["trade_date"])] = r
    cat = [c for c in full if c.get("area") in AREAS and c.get("maturityType") == mtype
           and c.get("product") in ("Base", "Peak")]
    if mtype != "Day" and cat:      # log what EEX sends for these contracts, so the delivery mapping can be checked
        print(mtype, "catalogue sample:", {k: cat[0].get(k) for k in ("area", "product", "shortCode", "maturity", "displayDay")})
    end = date.today(); start = end - timedelta(days=days)
    n_new = n_fail = n_odd = 0
    for c in cat:
        try:
            deliv = deliv_of(c, mtype)
        except (KeyError, ValueError, TypeError):
            continue
        p = dict(shortCode=c["shortCode"], commodity="POWER", pricing="F", area=c["area"], product=c["product"],
                 maturity=c["maturity"], startDate=str(start), endDate=str(end), maturityType=mtype, isRolling="true")
        for i in range(3):
            try:
                r = s.get(API, params=p, timeout=60)
                if r.status_code == 200:
                    j = r.json(); hx = {h: k for k, h in enumerate(j.get("header") or [])}
                    for x in j.get("data") or []:
                        g = lambda n: x[hx[n]] if n in hx else None      # noqa: E731
                        if g("settlPx") is None:
                            continue
                        key = (c["area"], c["product"], deliv, g("tradeDate"))
                        if key not in old:
                            n_new += 1
                        old[key] = dict(area=c["area"], product=c["product"], delivery=deliv, trade_date=g("tradeDate"),
                                        settlement=g("settlPx"), volume_mwh=v(g("totVolTrdd")),
                                        open_interest_lots=v(g("grossOpenInt")), short_code=c["shortCode"])
                        if mtype == "Weekend":
                            old[key].update(maturity=c["maturity"], weekend_n=str(c["shortCode"])[-1])
                            if not n_odd:      # once per run: what the API sends for a weekend contract
                                print("Weekend data header:", list(hx)); n_odd = 1
                    break
                if r.status_code in (400, 404):
                    break
            except (requests.RequestException, ValueError):
                pass
            time.sleep(3 * (i + 1))
        else:
            n_fail += 1
        time.sleep(0.3)
    rows = sorted(old.values(), key=lambda r: (r["area"], r["product"], r["delivery"], r["trade_date"]))
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=WE_FIELDS if mtype == "Weekend" else FIELDS); w.writeheader(); w.writerows(rows)
    print(f"{mtype} futures: {len(cat)} contracts listed, {n_fail} failed, {n_new} new rows, {len(rows)} in {out}")


ZRH = ZoneInfo("Europe/Zurich")
SLOTS = ((8, 50), (9, 50), (10, 45))       # Zurich; before the 09:00, 10:00 and 10:55 runs
M_FIELDS = ["fetched_utc", "slot", "area", "product", "delivery", "short_code", "trade_date", "first_seen_utc", "raw"]
TIME_KEYS = ("time", "Time", "timestamp", "Timestamp")


def slot_of(now_utc):
    """Nearest target slot in Zurich time, e.g. '0850'; 'off' when > 40 min from all (manual runs)."""
    loc = now_utc.astimezone(ZRH)
    best = min(SLOTS, key=lambda t: abs((loc.hour * 60 + loc.minute) - (t[0] * 60 + t[1])))
    off = abs((loc.hour * 60 + loc.minute) - (best[0] * 60 + best[1]))
    return f"{best[0]:02d}{best[1]:02d}" if off <= 40 else "off"


def morning(s, full, check):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    today = now.astimezone(ZRH).date()
    cat = [c for c in full if c.get("area") in AREAS and c.get("maturityType") == "Day" and c.get("product") in ("Base", "Peak")]
    want = []
    for c in cat:
        try:
            d = date.fromisoformat(deliv_of(c, "Day"))
        except (KeyError, ValueError, TypeError):
            continue
        if today <= d <= today + timedelta(days=4):
            want.append((c, d))
    start = today - timedelta(days=5)
    got, n_fail, fields_today, fields_prev, ages = [], 0, {}, {}, []
    for c, d in want:
        p = dict(shortCode=c["shortCode"], commodity="POWER", pricing="F", area=c["area"], product=c["product"],
                 maturity=c["maturity"], startDate=str(start), endDate=str(today + timedelta(days=1)), maturityType="Day",
                 isRolling="true")
        for i in range(3):
            try:
                r = s.get(API, params=p, timeout=60)
                if r.status_code == 200:
                    j = r.json(); hx = j.get("header") or []
                    for x in j.get("data") or []:
                        raw = {h: val for h, val in zip(hx, x) if val is not None}
                        td = str(raw.get("tradeDate", ""))[:10]
                        bucket = fields_today if td == str(today) else fields_prev
                        for k in raw:
                            bucket[k] = bucket.get(k, 0) + 1
                        if td == str(today):
                            for k, val in raw.items():          # minutes since a time-like field (status only)
                                if any(t in k for t in TIME_KEYS) and isinstance(val, str) and len(val) >= 16:
                                    try:
                                        tt = datetime.fromisoformat(val.replace("Z", "+00:00"))
                                        tt = tt if tt.tzinfo else tt.replace(tzinfo=ZRH)
                                        ages.append((k, round((now - tt).total_seconds() / 60)))
                                    except ValueError:
                                        pass
                        got.append(dict(area=c["area"], product=c["product"], delivery=d.isoformat(),
                                        short_code=c["shortCode"], trade_date=td,
                                        raw=json.dumps(raw, sort_keys=True, separators=(",", ":"))))
                    break
                if r.status_code in (400, 404):
                    break
            except (requests.RequestException, ValueError):
                pass
            time.sleep(3 * (i + 1))
        else:
            n_fail += 1
        time.sleep(0.3)
    print(f"morning {now.isoformat()} slot {slot_of(now)}: {len(want)} day contracts D..D+4, {n_fail} failed, "
          f"{len(got)} rows, {sum(1 for g in got if g['trade_date'] == str(today))} with today's trade date")
    print("fields on today's rows (name: count):", dict(sorted(fields_today.items())))
    print("fields on earlier rows (name: count):", dict(sorted(fields_prev.items())))
    tr = [len(g["raw"]) for g in got if g["trade_date"] == str(today)]
    if tr:
        print(f"mean raw row size today: {sum(tr) / len(tr):.0f} bytes")
    if ages:
        print("minutes since time-like fields on today's rows (field: min/max):",
              {k: (min(a for f, a in ages if f == k), max(a for f, a in ages if f == k)) for k in {f for f, _ in ages}})
    if check:
        return
    if slot_of(now) == "off" and os.environ.get("GITHUB_EVENT_NAME") == "schedule":
        print("scheduled run outside the 08:50 / 09:50 / 10:45 Zurich slots (other season): nothing written")
        return
    out = Path(os.environ.get("DATA_ROOT", ".")) / "data" / "eex" / "day_futures_morning.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    seen = {}
    if out.exists():
        with open(out, newline="") as f:
            for r in csv.DictReader(f):
                k = (r["area"], r["product"], r["delivery"], r["trade_date"], r["raw"])
                seen.setdefault(k, r["first_seen_utc"])
    new = out.exists()
    with open(out, "a", newline="") as f:             # append only: earlier snapshots are never rewritten
        w = csv.DictWriter(f, fieldnames=M_FIELDS)
        if not new:
            w.writeheader()
        for g in got:
            if g["trade_date"] != str(today):          # settled days: already in day_futures.csv
                continue
            k = (g["area"], g["product"], g["delivery"], g["trade_date"], g["raw"])
            w.writerow(dict(g, fetched_utc=now.isoformat(), slot=slot_of(now), first_seen_utc=seen.get(k, now.isoformat())))
    print(f"appended {sum(1 for g in got if g['trade_date'] == str(today))} rows to {out.name}")


def v(x):
    return "" if x is None else x


if __name__ == "__main__":
    main()
