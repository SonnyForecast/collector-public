#!/usr/bin/env python3
"""Daily source probe before the CH live runs (input fallback procedure, claude/input-fallback-findings.md §4,
6 Dec 2026). Why: on ~3 Dec DWD moved its open data to a new layout; ICON-EU stopped for three days and only the
availability log saw it (as 0, without an alert). This probe asks every source the live runs read whether it still
answers with the expected fields, units and a recent enough value, and exits 1 (red run, GitHub e-mails the owner)
when one does not, early enough (before 07:00 Zurich) to switch to a backup source.

Checks (each prints one line: name, ok / FAIL, counts, times; never values, URLs with tokens or response bodies):
  openmeteo_<model>  Open-Meteo previous-runs API, previous_day2 for tomorrow at 3 points (ecmwf_ifs025 = v10
                     weather, icon_seamless = 09:00 ICON delta): share of the 24 UTC hours with a value
  energy_charts_CH   Energy-Charts CH day-ahead prices: unit, newest hour covers today (Zurich)
  entsoe_A44_CH      ENTSO-E CH day-ahead prices for today: document parses, 24 hours (needs ENTSOE_TOKEN)
  dwd_icon_eu        DWD open data v1 layout: newest ICON-EU run listed is at most 12 h old
  availability       HPFC-data data/weather_fc/availability: newest available run per source within its limit

    DATA_ROOT=<HPFC-data copy> [ENTSOE_TOKEN=...] python probes/source_probe.py
"""
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "collectors"))
ROOT = Path(os.environ.get("DATA_ROOT", "data-repo"))
NOW = datetime.now(timezone.utc)
TODAY = NOW.astimezone(ZoneInfo("Europe/Zurich")).date()
TOMORROW = TODAY + timedelta(days=1)
UA = {"User-Agent": "collector-public source probe"}
PREV = "https://previous-runs-api.open-meteo.com/v1/forecast"
DWD_RUNS = "https://opendata.dwd.de/weather/nwp/v1/m/icon-eu/p/T_2M/r/"
# newest available run per source in the availability log must be younger than this (hours); sources the live runs
# do not read (dynamical_icon_eu: archive ended 3 Dec 2026, replaced by the DWD collector) are not listed
AVAIL_MAX_H = {"icon_eu": 18, "icon": 18, "ecmwf_ens": 30, "ecmwf_hres": 30, "gfs": 18, "dynamical_ens": 54}
results = []


def report(name, ok, msg):
    results.append(ok)
    print(f"{name}: {'ok' if ok else 'FAIL'} - {msg}", flush=True)


def safe(name, fn):
    try:
        try:
            fn()
        except (requests.ConnectionError, requests.Timeout):
            # one retry after 30 s: a single dropped connection (DWD 19 Dec 2026, "Remote end closed connection") is
            # not a source outage, and the collectors around it fetched fine
            import time
            time.sleep(30)
            fn()
    except Exception as ex:                       # type and short reason only (no URL with parameters, no body)
        report(name, False, f"{type(ex).__name__}: {re.sub(r'https?://[^ ]+', '<url>', str(ex))[:120]}")


def openmeteo(model):
    pts = pd.read_csv(ROOT / "data" / "weather_fc" / "points.csv").head(3)
    vars_ = ["temperature_2m", "shortwave_radiation", "wind_speed_100m"]
    shares = []
    for p in pts.itertuples():
        r = requests.get(PREV, params=dict(latitude=p.lat, longitude=p.lon, models=model, timezone="GMT",
                                           hourly=",".join(f"{v}_previous_day2" for v in vars_),
                                           start_date=str(TOMORROW), end_date=str(TOMORROW)), headers=UA, timeout=60)
        r.raise_for_status()
        j = r.json()
        units = j.get("hourly_units", {})
        bad = {v: units.get(f"{v}_previous_day2") for v, u in
               zip(vars_, ("°C", "W/m²", "km/h")) if units.get(f"{v}_previous_day2") != u}
        if bad:
            report(f"openmeteo_{model}", False, f"unexpected units {bad}"); return
        h = pd.DataFrame(j["hourly"])
        shares.append(h[[f"{v}_previous_day2" for v in vars_]].notna().all(axis=1).mean())
    s = min(shares)
    report(f"openmeteo_{model}", s >= 0.9, f"previous_day2 for {TOMORROW}: {s:.0%} of hours complete at {len(shares)} points")


def energy_charts():
    r = requests.get("https://api.energy-charts.info/price", params=dict(bzn="CH", start=str(TODAY - timedelta(days=1)),
                     end=str(TOMORROW)), headers=UA, timeout=60)
    r.raise_for_status()
    j = r.json()
    unit = str(j.get("unit", "")).replace(" ", "")
    ts = [t for t, v in zip(j.get("unix_seconds", []), j.get("price", [])) if v is not None]
    if unit not in ("EUR/MWh",):
        report("energy_charts_CH", False, f"unexpected unit {j.get('unit')!r}"); return
    last = datetime.fromtimestamp(max(ts), timezone.utc) if ts else None
    want = datetime.combine(TOMORROW, datetime.min.time(), ZoneInfo("Europe/Zurich")) - timedelta(minutes=15)
    ok = last is not None and last >= want.astimezone(timezone.utc) - timedelta(minutes=45)
    report("energy_charts_CH", ok, f"{len(ts)} values, newest {last:%Y-%m-%d %H:%M} UTC" if last else "no values")


def entsoe():
    tok = os.environ.get("ENTSOE_TOKEN")
    if not tok:
        print("entsoe_A44_CH: skipped - no ENTSOE_TOKEN"); return
    import entsoe_api as E
    a = datetime.combine(TODAY, datetime.min.time(), ZoneInfo("Europe/Zurich")).astimezone(timezone.utc)
    b = a + timedelta(days=1)
    x = E.fetch(tok, dict(documentType="A44", in_Domain=E.EIC["CH"], out_Domain=E.EIC["CH"],
                          periodStart=f"{a:%Y%m%d%H%M}", periodEnd=f"{b:%Y%m%d%H%M}"))
    if not x:
        report("entsoe_A44_CH", False, f"no document for {TODAY}"); return
    import xml.etree.ElementTree as ET
    root = ET.fromstring(x)
    n = {}
    for ts in E.children(root, "TimeSeries"):
        for per in E.children(ts, "Period"):
            for t, _ in E.period_points(ts, per, value_tag="price.amount"):
                n[pd.Timestamp(t).floor("h")] = 1
    hours = sum(1 for t in n if a <= t.to_pydatetime() < b)
    want = int((b - a).total_seconds() // 3600)
    report("entsoe_A44_CH", hours == want, f"{hours} of {want} hours for {TODAY}")


def dwd():
    r = requests.get(DWD_RUNS, headers=UA, timeout=60)
    r.raise_for_status()
    runs = re.findall(r'href="(\d{4}-\d{2}-\d{2}T\d{2})%3A00/"', r.text)
    if not runs:
        report("dwd_icon_eu", False, "no run folders listed (layout changed?)"); return
    last = datetime.strptime(max(runs), "%Y-%m-%dT%H").replace(tzinfo=timezone.utc)
    age = (NOW - last).total_seconds() / 3600
    report("dwd_icon_eu", age <= 12, f"{len(runs)} runs listed, newest {last:%Y-%m-%d %H}Z ({age:.0f} h old)")


def availability():
    f = ROOT / "data" / "weather_fc" / "availability" / f"{NOW:%Y-%m}.csv"
    if not f.exists() and NOW.day == 1:
        f = ROOT / "data" / "weather_fc" / "availability" / f"{NOW - timedelta(days=1):%Y-%m}.csv"
    d = pd.read_csv(f, parse_dates=["check_utc", "init_utc"])
    last_check = d.check_utc.max()
    d = d[(d.check_utc >= last_check - pd.Timedelta(hours=1)) & (d.available == 1)]
    newest = d.groupby("source").init_utc.max()
    for src, lim in AVAIL_MAX_H.items():
        t = newest.get(src)
        age = (pd.Timestamp(NOW).tz_localize(None) - t).total_seconds() / 3600 if t is not None else None
        ok = age is not None and age <= lim
        report(f"availability_{src}", ok, f"newest available run {t:%Y-%m-%d %H}Z ({age:.0f} h, limit {lim} h)"
               if t is not None else f"no available run in the last check ({last_check:%Y-%m-%d %H:%M} UTC)")
    chk_age = (pd.Timestamp(NOW).tz_localize(None) - last_check).total_seconds() / 3600
    report("availability_log", chk_age <= 14, f"last check {last_check:%Y-%m-%d %H:%M} UTC ({chk_age:.0f} h ago)")


if __name__ == "__main__":
    print(f"source probe {NOW:%Y-%m-%d %H:%M} UTC, today (Zurich) {TODAY}")
    safe("openmeteo_ecmwf_ifs025", lambda: openmeteo("ecmwf_ifs025"))
    safe("openmeteo_icon_seamless", lambda: openmeteo("icon_seamless"))
    safe("energy_charts_CH", energy_charts)
    safe("entsoe_A44_CH", entsoe)
    safe("dwd_icon_eu", dwd)
    safe("availability", availability)
    bad = results.count(False)
    print(f"{len(results) - bad} ok, {bad} failed")
    sys.exit(1 if bad else 0)
