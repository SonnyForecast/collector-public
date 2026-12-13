#!/usr/bin/env python3
"""Monthly gas and CO2 history for the structural shape model.

  World Bank Pink Sheet (CC BY 4.0): monthly 'Natural gas, Europe' (TTF, USD/mmbtu) -> data/fuels/CMO-Historical-Data-Monthly.xlsx
  EEX EUA primary auction results (current year, daily)                         -> data/fuels/eua_auctions_<year>.xlsx
  ECB reference rate EUR/USD, monthly average (EXR M.USD.EUR.SP00.A)            -> appended to data/fuels/eurusd_monthly.csv
     (completed months after the last one in the file only: the existing rows are never rewritten, so backtests
     stay reproducible)
The World Bank file URL carries a hash that changes monthly, so it is read from the commodity-markets page.

  Daily front-month futures (added 5 Dec 2026, multizone step 2 fuel inputs), Yahoo Finance chart API, from 2017:
     ICE Dutch TTF natural gas (TTF=F, EUR/MWh) and ICE Rotterdam coal API2 (MTF=F, USD/t)
     -> data/fuels/futures_daily.csv (trade_date, symbol, open, high, low, close, volume). Rows already stored are kept
     as they are (only new trade dates are added), so backtests stay reproducible. Personal, non-commercial use
     (Yahoo terms); the close of trade date t is known the evening of t.

  Hourly front-month TTF bars (added 13 Dec 2026, "mood signals" test: morning gas move from the previous settlement to
  09:00 / 10:00 Zurich), Yahoo Finance chart API interval 1h; Yahoo keeps the last ~730 days only, so every run adds
  the finished bars it has not stored yet -> data/fuels/futures_hourly.csv (ts_utc = bar start, symbol, open, high,
  low, close, volume). A bar is stored only once it has ended; stored rows are never rewritten. Same Yahoo terms."""
import re
import sys
from datetime import date
from pathlib import Path

import requests

import os as _os
# Data folder: the checked-out private data repo (env DATA_ROOT); default = next to this script
DATA_HOME = Path(_os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))

OUT = DATA_HOME / "data" / "fuels"
UA = {"User-Agent": "hpfc-data-archiver/0.1 (personal research)"}


def worldbank():
    page = requests.get("https://www.worldbank.org/en/research/commodity-markets", headers=UA, timeout=60).text
    url = re.search(r'https://thedocs\.worldbank\.org/[^"]+CMO-Historical-Data-Monthly\.xlsx', page).group(0)
    r = requests.get(url, headers=UA, timeout=120); r.raise_for_status()
    (OUT / "CMO-Historical-Data-Monthly.xlsx").write_bytes(r.content)
    print("world bank", url, len(r.content))


EUA_FIRST_YEAR = int(_os.environ.get("EUA_FIRST_YEAR", 2023))   # daily auction prices from here on (CO2 input)


def eua():
    """Current year every run; earlier years since EUA_FIRST_YEAR once (their reports are final)."""
    this = date.today().year
    for y in range(EUA_FIRST_YEAR, this + 1):
        f = OUT / f"eua_auctions_{y}.xlsx"
        if y < this and f.exists():
            continue
        url = f"https://public.eex-group.com/eex/eua-auction-report/emission-spot-primary-market-auction-report-{y}-data.xlsx"
        r = requests.get(url, headers=UA, timeout=120)
        if not r.ok:                          # older reports may sit under another name: log and go on
            print("eua auctions", y, "HTTP", r.status_code); continue
        f.write_bytes(r.content)
        print("eua auctions", y, len(r.content))


def eurusd():
    import csv
    import io
    f = OUT / "eurusd_monthly.csv"
    lines = f.read_text(encoding="utf-8").splitlines()
    last = [l for l in lines if l and not l.startswith("#")][-1].split(",")[0]
    r = requests.get("https://data-api.ecb.europa.eu/service/data/EXR/M.USD.EUR.SP00.A",
                     params={"format": "csvdata", "startPeriod": last}, headers=UA, timeout=60)
    r.raise_for_status()
    this_month = date.today().strftime("%Y-%m")
    new = []
    for row in csv.DictReader(io.StringIO(r.text)):
        m, v = row.get("TIME_PERIOD", ""), row.get("OBS_VALUE", "")
        if len(m) == 7 and last < m < this_month and v:
            x = float(v)
            if not 0.5 < x < 2.5:
                raise ValueError(f"implausible EUR/USD {x} for {m}")
            new.append(f"{m},{x:.4f}")
    if new:
        f.write_text("\n".join(lines + new) + "\n", encoding="utf-8")
    print("eur/usd", "added " + ", ".join(new) if new else "nothing new after " + last)


DAILY_SYMBOLS = ("TTF=F", "MTF=F")
DAILY_FIRST_YEAR = 2017


def futures_daily():
    import csv
    import datetime as dt
    f = OUT / "futures_daily.csv"
    fields = ["trade_date", "symbol", "open", "high", "low", "close", "volume"]
    have = {}
    if f.exists():
        for r in csv.DictReader(f.open(encoding="utf-8")):
            have[(r["trade_date"], r["symbol"])] = r
    today = date.today()
    for sym in DAILY_SYMBOLS:
        last = max((k[0] for k in have if k[1] == sym), default=None)
        y0 = int(last[:4]) if last else DAILY_FIRST_YEAR
        added = 0
        for y in range(y0, today.year + 1):
            p1 = int(dt.datetime(y, 1, 1, tzinfo=dt.timezone.utc).timestamp())
            p2 = int(dt.datetime(y + 1, 1, 1, tzinfo=dt.timezone.utc).timestamp())
            r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                             params={"period1": p1, "period2": p2, "interval": "1d"},
                             headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
            if r.status_code != 200:
                print("futures daily", sym, y, "status", r.status_code); continue
            res = (r.json().get("chart", {}).get("result") or [None])[0]
            if not res or not res.get("timestamp"):
                print("futures daily", sym, y, "no rows"); continue
            q = res["indicators"]["quote"][0]
            for i, t in enumerate(res["timestamp"]):
                d = dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%d")
                c = (q.get("close") or [None] * len(res["timestamp"]))[i]
                if c is None or d >= today.isoformat() or (d, sym) in have:
                    continue           # today's bar is not settled yet; stored rows are never rewritten
                have[(d, sym)] = {"trade_date": d, "symbol": sym, "volume": q.get("volume", [None])[i] or "",
                                  **{k: round(q[k][i], 4) if q.get(k) and q[k][i] is not None else ""
                                     for k in ("open", "high", "low", "close")}}
                added += 1
        n = sum(1 for k in have if k[1] == sym)
        print(f"futures daily {sym}: +{added} rows, {n} stored")
    rows = sorted(have.values(), key=lambda r: (r["symbol"], r["trade_date"]))
    with f.open("w", encoding="utf-8", newline="") as h:
        w = csv.DictWriter(h, fieldnames=fields); w.writeheader(); w.writerows(rows)


HOURLY_SYMBOLS = ("TTF=F",)


def futures_hourly():
    import csv
    import datetime as dt
    import time
    f = OUT / "futures_hourly.csv"
    fields = ["ts_utc", "symbol", "open", "high", "low", "close", "volume"]
    have = {}
    if f.exists():
        for r in csv.DictReader(f.open(encoding="utf-8")):
            have[(r["ts_utc"], r["symbol"])] = r
    now = time.time()
    for sym in HOURLY_SYMBOLS:
        added = 0
        # Yahoo refuses 1h requests reaching back more than 730 days: ask in 60-day windows from 725 days ago
        start = now - 725 * 86400
        while start < now:
            end = min(start + 60 * 86400, now)
            r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                             params={"period1": int(start), "period2": int(end), "interval": "1h"},
                             headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
            start = end
            if r.status_code != 200:
                print("futures hourly", sym, "status", r.status_code); continue
            res = (r.json().get("chart", {}).get("result") or [None])[0]
            if not res or not res.get("timestamp"):
                continue
            q = res["indicators"]["quote"][0]
            for i, t in enumerate(res["timestamp"]):
                if t + 3600 > now:
                    continue           # bar not finished yet
                ts = dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                c = (q.get("close") or [None] * len(res["timestamp"]))[i]
                if c is None or (ts, sym) in have:
                    continue
                have[(ts, sym)] = {"ts_utc": ts, "symbol": sym, "volume": q.get("volume", [None])[i] or "",
                                   **{k: round(q[k][i], 4) if q.get(k) and q[k][i] is not None else ""
                                      for k in ("open", "high", "low", "close")}}
                added += 1
        stored = sorted(k[0] for k in have if k[1] == sym)
        print(f"futures hourly {sym}: +{added} rows, {len(stored)} stored",
              f"{stored[0]} .. {stored[-1]}" if stored else "")
    rows = sorted(have.values(), key=lambda r: (r["symbol"], r["ts_utc"]))
    with f.open("w", encoding="utf-8", newline="") as h:
        w = csv.DictWriter(h, fieldnames=fields); w.writeheader(); w.writerows(rows)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    ok = True
    for f in (worldbank, eua, eurusd, futures_daily, futures_hourly):
        try:
            f()
        except Exception as e:  # keep the other source even if one fails
            print("FAILED", f.__name__, e); ok = False
    sys.exit(0 if ok else 1)
