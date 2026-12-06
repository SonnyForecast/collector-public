#!/usr/bin/env python3
"""GB inputs for the multi-zone price model (6 Dec 2026). GB is not coupled to SDAC; its hourly day-ahead auction
(N2EX / EPEX GB) clears ~09:56-10:00 UTC on D-1, i.e. after the 10:55 Zurich run in winter, so models use the
D-1 GB price as a lag at 09:00 / 10:00 / 10:55 and the D price only in a run after ~11:05 Zurich.

Parts (python collect_gb.py <part> [<part> ...]); every part only ADDS rows newer than the stored ones (stored rows
are never rewritten, so backtests stay reproducible), except where noted.
  fx      ECB euro reference rate, GBP per EUR, daily (published ~16:00 CET on the business day)
          -> data/gb/ecb_eurgbp_daily.csv (date, gbp_per_eur)
  imrp    LCCC Intermittent Market Reference Price = GB hourly day-ahead auction price (N2EX/EPEX volume-weighted),
          GBP/MWh, from Jun 2016; LCCC publishes it ~2 days later (history only)
          -> data/gb/lccc_imrp_hourly.csv (imrp_date, settlement_period 1-24, gbp_mwh)
  n2ex    Nord Pool N2EX day-ahead UK, GBP/MWh, the last 7 delivery days + tomorrow (the free portal keeps only a few
          days, so this must run daily), with Nord Pool's update time = publication time
          -> data/gb/nordpool_n2ex_da.csv (delivery_start_utc, delivery_end_utc, gbp_mwh, updated_at_utc)
  windfor Elexon WINDFOR: NESO transmission-connected wind generation forecast (MW), every publication between
          00:00 and 11:00 UTC (the ones a D-1 morning run can use), from 2022
          -> data/gb/elexon_windfor_<year>.csv.gz (publish_time_utc, start_time_utc, mw), year of publish_time
  ndfd    Elexon NDFD: NESO 2-14 day national demand forecast (daily peak MW), every publication, from 2022
          -> data/gb/elexon_ndfd.csv (publish_time_utc, forecast_date, mw)
  dademand NESO day-ahead national demand forecast, cardinal points of D+1, published ~08:45 UK time on D-1, from 2018
          (full NESO table re-read each run; rows already stored are kept)
          -> data/gb/neso_da_demand.csv.gz
Logs print counts and date ranges only."""
import csv
import gzip
import io
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "gb"
S = requests.Session()
S.headers["User-Agent"] = "Mozilla/5.0 (hpfc-data-archiver; personal research)"
ELEXON = "https://data.elexon.co.uk/bmrs/api/v1"
FIRST = os.environ.get("GB_FIRST", "2022-01-01")


def get(url, **kw):
    for i in range(5):
        try:
            r = S.get(url, timeout=120, **kw)
            if r.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(str(r.status_code))
            r.raise_for_status()
            return r
        except Exception as e:  # noqa: BLE001
            if i == 4:
                raise
            print("  retry", type(e).__name__, flush=True)
            time.sleep(10 * (i + 1))


def read_rows(f):
    if not f.exists():
        return []
    op = gzip.open if f.suffix == ".gz" else open
    with op(f, "rt", newline="") as h:
        return list(csv.reader(h))[1:]


def write_rows(f, header, rows):
    f.parent.mkdir(parents=True, exist_ok=True)
    op = gzip.open if f.suffix == ".gz" else open
    tmp = f.with_name(f.name + ".tmp")
    with op(tmp, "wt", newline="") as h:
        w = csv.writer(h); w.writerow(header); w.writerows(rows)
    tmp.replace(f)


def add_new(f, header, new, key_cols):
    """Append rows whose key is not stored yet; stored rows stay unchanged."""
    old = read_rows(f)
    seen = {tuple(r[i] for i in key_cols) for r in old}
    add = [r for r in new if tuple(r[i] for i in key_cols) not in seen]
    rows = sorted(old + add, key=lambda r: tuple(r[i] for i in key_cols))
    if add or not f.exists():
        write_rows(f, header, rows)
    print(f"{f.name}: +{len(add)} rows, {len(rows)} stored" + (f", {rows[0][key_cols[0]]} .. {rows[-1][key_cols[0]]}" if rows else ""), flush=True)


def fx():
    r = get("https://data-api.ecb.europa.eu/service/data/EXR/D.GBP.EUR.SP00.A",
            params={"startPeriod": "2015-01-01", "format": "csvdata"})
    rd = list(csv.DictReader(io.StringIO(r.text)))
    new = [[x["TIME_PERIOD"], x["OBS_VALUE"]] for x in rd if x.get("OBS_VALUE")]
    for d, v in new:
        if not 0.5 < float(v) < 1.5:
            raise ValueError(f"implausible GBP per EUR on {d}")
    add_new(OUT / "ecb_eurgbp_daily.csv", ["date", "gbp_per_eur"], new, [0])


def imrp():
    rid = "d0e58993-d8b2-4ab5-90e0-518b1e7b2f1e"
    new, off = [], 0
    while True:
        res = get("https://dp.lowcarboncontracts.uk/api/3/action/datastore_search",
                  params={"resource_id": rid, "limit": 32000, "offset": off, "sort": "_id asc"}).json()["result"]
        recs = res["records"]
        for x in recs:
            new.append([x["IMRP_Date"][:10], str(int(x["Settlement_Period"])), x["IMRP_Amount"]])
        off += len(recs)
        if not recs or off >= res.get("total", 0):
            break
    # one row per (date, period); the datastore holds no revisions
    add_new(OUT / "lccc_imrp_hourly.csv", ["imrp_date", "settlement_period", "gbp_mwh"],
            [r for r in new if r[2] not in ("", None)], [0, 1])


def n2ex():
    today = datetime.now(timezone.utc).date()
    new = []
    for k in range(-7, 2):
        day = (today + timedelta(days=k)).isoformat()
        r = S.get("https://dataportal-api.nordpoolgroup.com/api/DayAheadPrices", timeout=60,
                  params={"date": day, "market": "N2EX_DayAhead", "deliveryArea": "UK", "currency": "GBP"})
        if r.status_code != 200 or not r.text.strip():
            print("  n2ex", day, "HTTP", r.status_code, "(not published yet or not kept)"); continue
        j = r.json()
        up = j.get("updatedAt", "")
        for e in j.get("multiAreaEntries", []):
            v = e.get("entryPerArea", {}).get("UK")
            if v is not None:
                new.append([e["deliveryStart"], e["deliveryEnd"], str(v), up])
    add_new(OUT / "nordpool_n2ex_da.csv", ["delivery_start_utc", "delivery_end_utc", "gbp_mwh", "updated_at_utc"],
            new, [0])


def windfor():
    start = date.fromisoformat(FIRST)
    end = datetime.now(timezone.utc).date()
    by_year = {}
    for f in OUT.glob("elexon_windfor_*.csv.gz"):
        rows = read_rows(f)
        if rows:
            start = max(start, date.fromisoformat(max(r[0] for r in rows)[:10]))   # resume from the last stored day
    d = start
    while d <= end:
        d2 = min(d + timedelta(days=7), end + timedelta(days=1))
        rows = get(f"{ELEXON}/datasets/WINDFOR/stream",
                   params={"publishDateTimeFrom": f"{d}T00:00Z", "publishDateTimeTo": f"{d2}T00:00Z"}).json()
        for x in rows:
            pt = x["publishTime"]
            if int(pt[11:13]) < 11:
                by_year.setdefault(pt[:4], []).append([pt, x["startTime"], str(x["generation"])])
        d = d2
    for y, new in sorted(by_year.items()):
        add_new(OUT / f"elexon_windfor_{y}.csv.gz", ["publish_time_utc", "start_time_utc", "mw"], new, [0, 1])


def ndfd():
    f = OUT / "elexon_ndfd.csv"
    rows = read_rows(f)
    start = date.fromisoformat(max(r[0] for r in rows)[:10]) if rows else date.fromisoformat(FIRST)
    end = datetime.now(timezone.utc).date()
    new, d = [], start
    while d <= end:
        d2 = min(d + timedelta(days=28), end + timedelta(days=1))
        for x in get(f"{ELEXON}/datasets/NDFD/stream",
                     params={"publishDateTimeFrom": f"{d}T00:00Z", "publishDateTimeTo": f"{d2}T00:00Z"}).json():
            new.append([x["publishTime"], x["forecastDate"], str(x["demand"])])
        d = d2
    add_new(f, ["publish_time_utc", "forecast_date", "mw"], new, [0, 1])


def dademand():
    pk = get("https://api.neso.energy/api/3/action/package_show", params={"id": "1-day-ahead-demand-forecast"}).json()
    res = [x for x in pk["result"]["resources"] if "Historic" in (x.get("name") or "")][0]
    r = get(res["url"])
    rd = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    header, body = rd[0], [x for x in rd[1:] if x]
    keys = [header.index(c) for c in ("FORECAST_TIMESTAMP", "TARGETDATE", "CP_ST_TIME", "CP_TYPE") if c in header]
    if len(keys) < 3:
        raise ValueError("NESO day-ahead demand: expected columns missing")
    print("neso da demand columns", header, flush=True)
    add_new(OUT / "neso_da_demand.csv.gz", header, body, keys)


PARTS = {"fx": fx, "imrp": imrp, "n2ex": n2ex, "windfor": windfor, "ndfd": ndfd, "dademand": dademand}

if __name__ == "__main__":
    rc = 0
    for p in sys.argv[1:] or list(PARTS):
        try:
            PARTS[p]()
        except Exception as e:  # noqa: BLE001
            print(f"::error::gb {p} failed: {type(e).__name__}", flush=True); rc = 1
    sys.exit(rc)
