"""Day-ahead prices from SMARD (Bundesnetzagentur) chart_data, 15-min, for CH and neighbour zones.

Source: https://www.smard.de/app/chart_data/<filter>/DE/<filter>_DE_<res>_<week start ms>.json, weekly files listed in
index_<res>.json. Values are EUR/MWh; time stamps are interval starts in UTC (ms). Licence on the SMARD site: CC BY 4.0
(Bundesnetzagentur | SMARD.de).

Output (DATA_ROOT = data checkout):
  data/smard/prices/<ZONE>_<year>.csv.gz   ts_utc, price_eur_mwh, first_seen_utc
      one row per quarter-hour, key ts_utc (UTC interval start); where the auction was hourly, SMARD repeats the hourly
      price in each quarter-hour (kept as served); first_seen_utc = the first fetch that held the value (kept when the value is
      fetched again); a changed value replaces the stored one and is counted in the log.
  data/smard/prices/first_seen.csv         zone, delivery_day (Europe/Berlin), first_complete_utc
      first fetch in which all quarter-hours of that delivery day were present (only days after today, Berlin).

Default: the last 2 weekly files per zone. --from YYYY-MM-DD backfills from that date. A zone or host that does not answer is
skipped after 2 short tries; the others go on. Logs: counts and date ranges only.
"""
import argparse
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(os.environ.get("DATA_ROOT", "."))
OUT = ROOT / "data" / "smard" / "prices"
BASE = "https://www.smard.de/app/chart_data"
# filter ids, each matched against the stored day-ahead prices of the same zone on sample weeks of 2026
# (Jan, both DST weeks, Jun, Jul, Dec; hourly and 15-min): no difference above 0.01 EUR/MWh
ZONES = {"CH": 259, "DE-LU": 4169, "AT": 4170, "FR": 254, "IT-North": 255, "BE": 4996, "NL": 256,
         "PL": 257, "CZ": 261, "DK1": 252, "DK2": 253}
NOW = pd.Timestamp(datetime.now(timezone.utc).replace(microsecond=0))
UA = {"User-Agent": "collector (public data)"}


def get(url):
    for i in range(2):
        try:
            r = requests.get(url, headers=UA, timeout=30)
            if r.status_code == 200:
                return r.json()
        except (requests.RequestException, ValueError):
            pass
        time.sleep(3)
    return None


def fetch_zone(zone, fid, start, end=None):
    rows = []
    ix = get(f"{BASE}/{fid}/DE/index_quarterhour.json")
    if not ix:
        return None
    ts = ix.get("timestamps", [])
    ts = ts[-2:] if start is None else [t for t in ts if pd.Timestamp(t, unit="ms", tz="UTC") >= start - pd.Timedelta(days=7)]
    if end is not None:                         # --to: weekly files that start before the end only
        ts = [t for t in ts if pd.Timestamp(t, unit="ms", tz="UTC") < end]
    for t in ts:
        j = get(f"{BASE}/{fid}/DE/{fid}_DE_quarterhour_{t}.json")
        if j is None:
            return None
        rows += [(a, b) for a, b in j.get("series", []) if b is not None]
        time.sleep(0.3)
    if not rows:
        return pd.DataFrame(columns=["ts_utc", "price_eur_mwh"])
    d = pd.DataFrame(rows, columns=["ms", "price_eur_mwh"])
    d["ts_utc"] = pd.to_datetime(d.ms, unit="ms", utc=True)
    if start is not None:
        d = d[d.ts_utc >= start]
    if end is not None:
        d = d[d.ts_utc < end]
    return d.drop_duplicates("ts_utc", keep="last")[["ts_utc", "price_eur_mwh"]]


def store(zone, new):
    fs = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
    added = changed = 0
    for y, part in new.groupby(new.ts_utc.dt.year):
        f = OUT / f"{zone}_{y}.csv.gz"
        part = part.assign(ts_utc=part.ts_utc.dt.strftime("%Y-%m-%dT%H:%M"))
        if f.exists():
            old = pd.read_csv(f, dtype={"ts_utc": str, "first_seen_utc": str})
            m = part.merge(old[["ts_utc", "price_eur_mwh", "first_seen_utc"]], on="ts_utc", how="left",
                           suffixes=("", "_old"))
            added += int(m.price_eur_mwh_old.isna().sum())
            changed += int(((m.price_eur_mwh - m.price_eur_mwh_old).abs() > 1e-9).sum())
            m["first_seen_utc"] = m.first_seen_utc.fillna(fs)
            keep = old[~old.ts_utc.isin(m.ts_utc)]
            out = pd.concat([keep, m[["ts_utc", "price_eur_mwh", "first_seen_utc"]]])
        else:
            added += len(part)
            out = part.assign(first_seen_utc=fs)
        out = out.sort_values("ts_utc")
        f.parent.mkdir(parents=True, exist_ok=True)
        out.to_csv(f, index=False, compression={"method": "gzip", "mtime": 0})
    return added, changed


def first_complete(zone, new):
    f = OUT / "first_seen.csv"
    fs = pd.read_csv(f) if f.exists() else pd.DataFrame(columns=["zone", "delivery_day", "first_complete_utc"])
    q = new
    if q.empty:
        return 0
    day = q.ts_utc.dt.tz_convert("Europe/Berlin").dt.date.astype(str)
    cnt = q.groupby(day).size()
    full = []
    for d, n in cnt.items():
        lo = pd.Timestamp(d, tz="Europe/Berlin")
        expect = int(((lo + pd.DateOffset(days=1)) - lo).total_seconds() // 900)
        if n >= expect:
            full.append(d)
    today = NOW.tz_convert("Europe/Berlin").date().isoformat()
    full = [d for d in full if d > today]       # only days still being published, so the time is a real first sighting
    have = set(fs[fs.zone == zone].delivery_day.astype(str))
    add = [d for d in full if d not in have]
    if add:
        fs = pd.concat([fs, pd.DataFrame({"zone": zone, "delivery_day": add,
                                          "first_complete_utc": NOW.strftime("%Y-%m-%dT%H:%M:%SZ")})])
        fs.sort_values(["zone", "delivery_day"]).to_csv(f, index=False)
    return len(add)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", default=os.environ.get("SMARD_FROM") or None)
    ap.add_argument("--to", dest="end", default=os.environ.get("SMARD_TO") or None,
                    help="with --from: stop before this day (YYYY-MM-DD), to backfill in chunks")
    a = ap.parse_args()
    start = pd.Timestamp(a.start, tz="UTC") if a.start else None
    end = pd.Timestamp(a.end, tz="UTC") if (a.end and start is not None) else None
    failed = []
    for zone, fid in ZONES.items():
        d = fetch_zone(zone, fid, start, end)
        if d is None:
            print(f"{zone}: not served, skipped"); failed.append(zone); continue
        if d.empty:
            print(f"{zone}: no values"); continue
        added, changed = store(zone, d)
        nf = first_complete(zone, d) if start is None else 0
        print(f"{zone}: {len(d)} values {d.ts_utc.min():%Y-%m-%d %H:%M} .. {d.ts_utc.max():%Y-%m-%d %H:%M} UTC, "
              f"{added} new, {changed} changed, {nf} new complete days")
    if failed:
        print(f"failed: {', '.join(failed)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
