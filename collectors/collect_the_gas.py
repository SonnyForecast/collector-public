#!/usr/bin/env python3
"""Trading Hub Europe (German gas market area): daily average gas price at the virtual trading point and imbalance prices.

Source: THE's open XML export, no login (https://api.tradinghub.eu/api/dataexport/manual/en). A gas day runs from 06:00 to 06:00
German time. The manual: the current gas day is provisional, the day before is replaced by its final value, older days do not change;
fetch the day before once a day after 07:00 German time; do not repeat full downloads.

Output in data/gas/:
  the_vtp.csv.gz            final prices (report PricesEnergyImbalance), one row per gas day, EUR/MWh:
      gas_day, vtp_average, imbalance_positive, imbalance_negative, system_buy, system_sell, version, fetched_utc
      A changed row is added as a new version. fetched_utc is a real "seen by" time only for days collected daily; in the
      history it is the time of the download.
  the_vtp_snapshots.csv.gz  provisional daily index as shown at each fetch (report PricesEnergyImbalancePreliminary):
      fetched_utc, gas_day_now, field (yesterday / today / tomorrow), stamp (as published), index

    python collect_the_gas.py [--start 2021-10-01] [--wait 60]     # default start: 14 days back
--wait: minutes to keep asking (every 5 min) until the gas day that ended this morning is there.
Logs: counts and dates only.
"""
import argparse
import os
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

OUT = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent)) / "data" / "gas"
BASE = "https://api.tradinghub.eu/api/dataexport/xmlexport/"
HEAD = {"User-Agent": "gas-price-collector/1.0"}
FIELDS = {"VTPDailyAveragePrice": "vtp_average", "PositiveEnergyImbalancePrice": "imbalance_positive",
          "NegativeEnergyImbalancePrice": "imbalance_negative", "MarginalPriceSystemBuy": "system_buy",
          "MarginalPriceSystemSell": "system_sell"}
VAL = list(FIELDS.values())


def now_utc():
    return datetime.now(timezone.utc)


def stamp():
    return now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")


def gas_day_now():
    return (now_utc().astimezone(ZoneInfo("Europe/Berlin")) - timedelta(hours=6)).date()


def get(report, **params):
    err = ""
    for k in range(4):
        try:
            r = requests.get(BASE + report, params=params, headers=HEAD, timeout=120)
            if r.status_code in (429, 503):
                err = f"HTTP {r.status_code}"
                time.sleep(min(int(r.headers.get("Retry-After", 30) or 30), 120))
                continue
            r.raise_for_status()
            return ET.fromstring(r.content)
        except (requests.RequestException, ET.ParseError, ValueError) as e:
            err = type(e).__name__
            time.sleep(10 * (k + 1))
    raise RuntimeError(f"{report}: {err}")


def final(start, end):
    rows = []
    for x in get("PricesEnergyImbalance", startDate=start, endDate=end):
        v = {c.tag: c.text for c in x}
        if v.get("Unit") != "EUR/MWh":
            raise RuntimeError("unexpected unit")
        rows.append({"gas_day": v["Gasday"][:10], **{n: float(v[t]) if v.get(t) else float("nan") for t, n in FIELDS.items()}})
    d = pd.DataFrame(rows, columns=["gas_day", *VAL])
    if d.gas_day.duplicated().any():
        raise RuntimeError("repeated gas days")
    d = d[d.gas_day < str(gas_day_now())]          # the running gas day is not final
    return d[d.vtp_average.notna()]


def merge(old, new, now):
    new = new.assign(version=1, fetched_utc=now)
    if old is None:
        return new, len(new), 0
    cur = old.sort_values("version").drop_duplicates("gas_day", keep="last").set_index("gas_day")
    n = new.set_index("gas_day")
    both = n.index.intersection(cur.index)
    a, b = n.loc[both, VAL], cur.loc[both, VAL]
    diff = (((a - b).abs() > 1e-6) | (a.isna() != b.isna())).any(axis=1)
    rev = n.loc[diff[diff].index].copy()
    rev["version"] = cur.loc[rev.index, "version"] + 1
    add = n.loc[n.index.difference(cur.index)]
    return pd.concat([old, *[x.reset_index()[old.columns] for x in (add, rev) if len(x)]], ignore_index=True), len(add), len(rev)


def snapshot():
    x = get("PricesEnergyImbalancePreliminary")
    v = {c.tag: c.text for c in x.iter()}
    rows = []
    for f in ("Yesterday", "Today", "Tomorrow"):
        p, s = v.get(f"GasdayIndexPriceEEX{f}"), v.get(f"GasdayIndexPriceEEX{f}Date")
        if p and s and not s.startswith("1900"):   # 1900 = no value yet
            rows.append([stamp(), str(gas_day_now()), f.lower(), s, float(p)])
    return pd.DataFrame(rows, columns=["fetched_utc", "gas_day_now", "field", "stamp", "index"])


def write(d, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    d.to_csv(path, index=False, compression={"method": "gzip", "mtime": 0})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default=None)
    ap.add_argument("--wait", type=int, default=0)
    a = ap.parse_args()
    f = OUT / "the_vtp.csv.gz"
    old = pd.read_csv(f) if f.exists() else None
    start = a.start or str(gas_day_now() - timedelta(days=14))
    until, tries = time.time() + a.wait * 60, 0
    while True:
        want, tries = str(gas_day_now() - timedelta(days=1)), tries + 1
        new = final(start, str(gas_day_now()))
        if want in set(new.gas_day) or time.time() + 300 > until:
            break
        time.sleep(300)
        start = str(gas_day_now() - timedelta(days=14)) if a.start is None else a.start
    if new.empty:
        print("no rows")
        return 1
    old, n, r = merge(old, new, stamp())
    write(old.sort_values(["gas_day", "version"]), f)
    print(f"final: {len(new)} gas days {new.gas_day.min()} to {new.gas_day.max()}, {n} new, {r} changed, {tries} tries; "
          f"stored {len(old)} rows, last gas day {old.gas_day.max()}")
    rc = 0
    if new.gas_day.max() < str(gas_day_now() - timedelta(days=2)):
        print("::warning::last gas day is older than two days")
        rc = 1
    s = snapshot()
    g = OUT / "the_vtp_snapshots.csv.gz"
    write(pd.concat([pd.read_csv(g), s], ignore_index=True) if g.exists() else s, g)
    print(f"snapshot: {len(s)} fields")
    return rc


if __name__ == "__main__":
    sys.exit(main())
