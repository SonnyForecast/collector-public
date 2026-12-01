"""EPEX SPOT day-ahead aggregated curves from the public market-results page (research only, internal use; see the
project doc claude/data-licences.md). Added 1 Dec 2026 (Bid-curve chat, Sheet tasks 54/55).

The page serves only a window of about three delivery days, so this runs daily and keeps what it sees.
One page per area and delivery day holds the whole day: drupalSettings.charts.aggregated (demand / supply step
curves per quarter-hour, x = MWh, y = EUR/MWh) and charts.details (clearing price per quarter-hour).

Writes into DATA_ROOT (the HPFC-data checkout):
  data/epex_curves/<AREA>/<YYYY>/<YYYY-MM-DD>.json.gz   {area, auction, delivery_date, last_update, fetched_utc,
                                                         periods: {"00Q1": {"price": p, "demand": [[x, y], ...],
                                                                            "supply": [[x, y], ...]}, ...}}
Skips days already stored with all periods. Polite: one request per area and day, a pause between requests, no retry
on a bot challenge (HTTP 202 / no data): it logs "challenged" and moves on — never try to get round it.
Logs print counts and status only."""
import argparse
import gzip
import html
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

URL = ("https://www.epexspot.com/en/market-results?market_area={area}&auction={auction}&trading_date={td}"
       "&delivery_date={dd}&underlying_year=&modality=Auction&sub_modality=DayAhead&technology="
       "&data_mode=aggregated&period=&production_period=&product=15")
AUCTION = {"CH": "CH"}  # everything else: SDAC (MRC)
UA = "collector-public research job (github.com/SonnyForecast/collector-public)"
SETTINGS = re.compile(r'<script[^>]*data-drupal-selector="drupal-settings-json"[^>]*>(.*?)</script>', re.S)
UPDATE = re.compile(r"Last update:\s*([^<(]+)\(([^)]*)\)")


def parse(page):
    m = SETTINGS.search(page)
    if not m:
        return None
    try:
        s = json.loads(m.group(1))
    except ValueError:
        s = json.loads(html.unescape(m.group(1)))
    ch = s.get("charts") or {}
    agg = ch.get("aggregated")
    if not agg:
        return None
    agg = json.loads(agg) if isinstance(agg, str) else agg
    if not agg or "demand" not in agg:
        return None
    det = ch.get("details")
    det = json.loads(det) if isinstance(det, str) else (det or {})
    eq = det.get("equilibrium", {}) if isinstance(det, dict) else {}
    periods = {}
    for k, pts in agg["demand"]["data"].items():
        periods[k] = {"price": (eq.get(k) or {}).get("price"),
                      "demand": [[p["x"], p["y"]] for p in pts],
                      "supply": [[p["x"], p["y"]] for p in agg.get("supply", {}).get("data", {}).get(k, [])]}
    u = UPDATE.search(page)
    last = " ".join((u.group(1) + " " + u.group(2)).split()) if u else None
    return periods, last


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--areas", default="CH,DE-LU,FR,AT")
    ap.add_argument("--days", default="-1,0,1", help="delivery days relative to today (UTC)")
    ap.add_argument("--pause", type=float, default=20.0)
    a = ap.parse_args()
    root = Path(os.environ.get("DATA_ROOT", ".")) / "data" / "epex_curves"
    today = datetime.now(timezone.utc).date()
    s = requests.Session()
    s.headers["User-Agent"] = UA
    stats = {"stored": 0, "have": 0, "empty": 0, "challenged": 0, "error": 0}
    first = True
    for off in [int(x) for x in a.days.split(",")]:
        dd = today + timedelta(days=off)
        for area in a.areas.split(","):
            f = root / area / f"{dd.year}" / f"{dd.isoformat()}.json.gz"
            if f.exists():
                try:
                    if len(json.loads(gzip.decompress(f.read_bytes()))["periods"]) >= 92:
                        stats["have"] += 1
                        continue
                except Exception:
                    pass
            if not first:
                time.sleep(a.pause)
            first = False
            auction = AUCTION.get(area, "MRC")
            try:
                r = s.get(URL.format(area=area, auction=auction, td=(dd - timedelta(days=1)).isoformat(),
                                     dd=dd.isoformat()), timeout=180)
            except requests.RequestException as e:
                print(f"{area} {dd}: error {type(e).__name__}")
                stats["error"] += 1
                continue
            if r.status_code != 200 or not r.text:
                print(f"{area} {dd}: challenged or refused (HTTP {r.status_code}, {len(r.content)} bytes)")
                stats["challenged"] += 1
                continue
            got = parse(r.text)
            if not got:
                print(f"{area} {dd}: no curve data on the page (HTTP 200, {len(r.content)} bytes)")
                stats["empty"] += 1
                continue
            periods, last = got
            # the page falls back to another day when the asked one is outside its window: check the label
            first_key = next(iter(periods))
            if f"delivery_date={dd.isoformat()}" not in r.url or dd.strftime("%d %B %Y") not in r.text:
                print(f"{area} {dd}: page shows another delivery day; skipped")
                stats["empty"] += 1
                continue
            f.parent.mkdir(parents=True, exist_ok=True)
            rec = {"area": area, "auction": auction, "delivery_date": dd.isoformat(), "last_update": last,
                   "fetched_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "periods": periods}
            f.write_bytes(gzip.compress(json.dumps(rec, separators=(",", ":")).encode()))
            npts = sum(len(p["demand"]) + len(p["supply"]) for p in periods.values())
            print(f"{area} {dd}: stored {len(periods)} periods, {npts} curve points (first {first_key})")
            stats["stored"] += 1
    print("summary", json.dumps(stats))
    if stats["stored"] == 0 and stats["have"] == 0:
        sys.exit(2)


if __name__ == "__main__":
    main()
