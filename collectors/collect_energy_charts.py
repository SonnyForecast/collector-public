#!/usr/bin/env python3
"""Refresh raw data into data/raw/ (run on your own PC; needs internet).

  python collect_data.py                 # everything
  python collect_data.py spot            # only hourly spot prices
  python collect_data.py futures bfe     # futures + Swiss reservoir levels

Sources
  futures : Energy-Charts (Fraunhofer ISE, CC BY 4.0) - EEX base power futures settlements
            (year/quarter/month/week) for CH, DE, FR, AT, daily since 2021
  spot    : Energy-Charts API hourly day-ahead prices for CH, DE-LU, FR, IT-North, AT.
            Cached per year, so a rerun after a 429/503 only fetches what is missing.
            Falls back to ENTSO-E (entsoe-py) if ENTSOE_API_KEY is set and Energy-Charts fails.
  spot_ring: same for the ring zones NL, BE, DK1, DK2, PL, CZ (from 2015 if served; no ENTSO-E fallback)
  spot_history: core zones 2015-2018 from Energy-Charts in place of the ENTSO-E files (DE-AT-LU before Oct 2018);
            replaces a year only if complete and in agreement with the stored file (manual / backfill part)
  bfe     : SFOE weekly reservoir fill levels (4 regions, since 2000)
"""
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

import os as _os
# Data folder: the checked-out private data repo (env DATA_ROOT); default = next to this script
DATA_HOME = Path(_os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))

ROOT = DATA_HOME / "data"
EC = Path(os.environ["EC_DIR"]) if os.environ.get("EC_DIR") else ROOT / "energy_charts"   # EC_DIR: build cache
UA = {"User-Agent": "hpfc-data-archiver/0.1 (personal research)"}
ZONES = ["CH", "DE-LU", "FR", "IT-North", "AT"]
ENTSOE_CODE = {"CH": "CH", "DE-LU": "DE_LU", "FR": "FR", "IT-North": "IT_NORD", "AT": "AT"}


# Circuit breaker (25 Dec 2026): Energy-Charts' API answered 503 / timed out from 23 Dec; each URL then took up to
# 12 x 90 s and the energy_charts.yml job hit its 90 min timeout before the later targets (BFE reservoirs) and the
# final commit. After one URL of a host has given up, later calls to that host get a single short try. EC_DOWN_FILE
# (set by the workflow) carries this to the next script of the same job. A healthy source is never affected.
_DOWN = set()
_DOWN_FILE = os.environ.get("EC_DOWN_FILE")


def _host(url):
    return url.split("/")[2] if "//" in url else url


def _is_down(host):
    if host in _DOWN:
        return True
    try:
        return bool(_DOWN_FILE) and host in Path(_DOWN_FILE).read_text().split()
    except OSError:
        return False


def get(url, tries=12):
    host = _host(url)
    down = _is_down(host)
    if down:
        tries = 1
    for i in range(tries):
        try:
            r = requests.get(url, headers=UA, timeout=30 if down else 90)
        except requests.RequestException as e:
            print("  network error, retrying:", e)
            if i + 1 < tries:
                time.sleep(10)
            continue
        if r.status_code in (429, 502, 503, 504):
            wait = min(20 * (i + 1), 120)
            print(f"  HTTP {r.status_code}" + (f", waiting {wait}s" if i + 1 < tries else ", giving up"))
            if i + 1 < tries:
                time.sleep(wait)
            continue
        r.raise_for_status()
        return r
    if not down:
        _DOWN.add(host)
        if _DOWN_FILE:
            try:
                with open(_DOWN_FILE, "a") as fh:
                    fh.write(host + "\n")
            except OSError:
                pass
    raise RuntimeError(f"gave up: {url}")


def futures():
    EC.mkdir(parents=True, exist_ok=True)
    for c in ["ch", "de", "fr", "at"]:
        # DE also carries EEX THE gas futures (daily settlements per contract since 2021).
        kinds = ["power_year", "power_quarter", "power_month", "power_week"]
        if c == "de":
            kinds += ["gas_month", "gas_year"]
        for k in kinds:
            r = get(f"https://www.energy-charts.info/charts/price_futures/data/{c}/{k}.json")
            (EC / f"ec_futures_{c}_{k}.json").write_text(r.text, encoding="utf-8")
            print("futures", c, k, f"{len(r.text) / 1e3:.0f} kB"); time.sleep(1)


def _spot_year_entsoe(zone, y, end):
    import pandas as pd
    from entsoe import EntsoePandasClient
    cl = EntsoePandasClient(api_key=os.environ["ENTSOE_API_KEY"])
    s = cl.query_day_ahead_prices(ENTSOE_CODE[zone], start=pd.Timestamp(f"{y}-01-01", tz="Europe/Zurich"),
                                  end=pd.Timestamp(end, tz="Europe/Zurich"))
    return {"unix_seconds": [int(t.timestamp()) for t in s.index], "price": [float(v) for v in s.values]}


def _keep_dropped(new, old, label):
    """Merge a fresh year response with the stored year file. Values the source still serves win (revisions are taken
    up); timestamps the source no longer serves are kept from the stored file and counted in the log. Why (6 Dec 2026):
    Energy-Charts stopped serving CH 30 Nov 2026 22:15–22:45 UTC between the 2 and 3 Dec runs, and the old full
    overwrite dropped three quarter-hours from stored history. Logs: counts only (public repo)."""
    have = dict(zip(new["unix_seconds"], new["price"]))       # nulls stay as served unless a stored value exists
    kept = 0
    for t, p in zip(old.get("unix_seconds") or [], old.get("price") or []):
        if p is not None and have.get(t) is None:
            have[t] = p; kept += 1
    if kept:
        print(f"  {label}: source no longer serves {kept} stored points; kept from the stored file")
    ts = sorted(have)
    return {"unix_seconds": ts, "price": [have[t] for t in ts]}


def _year_complete(unix_seconds, y):
    """True if a stored year file reaches 31 Dec of year y (UTC). A past year that stops earlier (e.g. the source was
    down at the turn of the year) is fetched again instead of being reused from the cache."""
    return bool(unix_seconds) and max(unix_seconds) >= datetime(y, 12, 31, tzinfo=timezone.utc).timestamp()


def spot(first_year=2019):
    cache = EC / "spot_years"; cache.mkdir(parents=True, exist_ok=True)
    this = date.today().year
    for z in ZONES:
        ts, px = [], []
        for y in range(first_year, this + 1):
            f = cache / f"{z}_{y}.json"
            old = json.loads(f.read_text(encoding="utf-8")) if f.exists() and y < this else None
            if old is not None and _year_complete(old["unix_seconds"], y):   # past years never change: reuse cache
                j = old
            elif old is not None:                # past year cut short: try again, keep the stored file on failure
                try:
                    j = get(f"https://api.energy-charts.info/price?bzn={z}&start={y}-01-01&end={y + 1}-01-01").json()
                    j = _keep_dropped({"unix_seconds": j["unix_seconds"], "price": j["price"]}, old, f"{z} {y}")
                    f.write_text(json.dumps(j), encoding="utf-8"); time.sleep(4)
                    print(f"spot {z} {y}: incomplete past year fetched again")
                except Exception as e:
                    print(f"spot {z} {y}: incomplete past year not served ({type(e).__name__}); stored file kept")
                    j = old
            else:
                end = f"{y + 1}-01-01" if y < this else (date.today() + timedelta(days=2)).isoformat()
                try:
                    j = get(f"https://api.energy-charts.info/price?bzn={z}&start={y}-01-01&end={end}").json()
                    j = {"unix_seconds": j["unix_seconds"], "price": j["price"]}
                except Exception as e:
                    if not os.environ.get("ENTSOE_API_KEY"):
                        raise
                    print(f"  Energy-Charts failed ({e}); using ENTSO-E")
                    j = _spot_year_entsoe(z, y, end)
                if f.exists():
                    j = _keep_dropped(j, json.loads(f.read_text(encoding="utf-8")), f"{z} {y}")
                f.write_text(json.dumps(j), encoding="utf-8"); time.sleep(4)
            ts += j["unix_seconds"]; px += j["price"]
            print("spot", z, y, len(j["unix_seconds"]), "points")
        (EC / f"ec_spot_{z}.json").write_text(json.dumps(
            {"bzn": z, "unix_seconds": ts, "price": px, "source": "Energy-Charts API (CC BY 4.0)"}), encoding="utf-8")


# Ring zones (1 Dec 2026): north-western neighbours of the core markets, Energy-Charts bidding-zone names. Same
# year-file format as the core zones, plus the response's license_info (SMARD / Bundesnetzagentur, CC BY 4.0) and
# "source". No ENTSO-E fallback here: ENTSO-E A44 prices are research-only, so a missing year stays missing and is
# reported (counts only); the research fallback lives in data/entsoe/europe/price_*.
RING_ZONES = ["NL", "BE", "DK1", "DK2", "PL", "CZ"]


def spot_ring(first_year=None):
    first_year = int(first_year or os.environ.get("RING_FIRST_YEAR", 2015))
    cache = EC / "spot_years"; cache.mkdir(parents=True, exist_ok=True)
    this = date.today().year
    for z in RING_ZONES:
        for y in range(first_year, this + 1):
            f = cache / f"{z}_{y}.json"
            if f.exists() and y < this and _year_complete(json.loads(f.read_text(encoding="utf-8")).get("unix_seconds"), y):
                continue
            end = f"{y + 1}-01-01" if y < this else (date.today() + timedelta(days=2)).isoformat()
            try:
                j = get(f"https://api.energy-charts.info/price?bzn={z}&start={y}-01-01&end={end}", tries=6).json()
            except Exception as e:
                print(f"ring spot {z} {y}: not served ({type(e).__name__})"); time.sleep(4); continue
            ts, px = j.get("unix_seconds") or [], j.get("price") or []
            n_ok = sum(p is not None for p in px)
            if n_ok == 0:
                print(f"ring spot {z} {y}: empty"); time.sleep(4); continue
            f.write_text(json.dumps({"unix_seconds": ts, "price": px, "license_info": j.get("license_info"),
                                     "source": "Energy-Charts API (SMARD / Bundesnetzagentur, CC BY 4.0)"}),
                         encoding="utf-8")
            print(f"ring spot {z} {y}: {len(ts)} points, {len(ts) - n_ok} null"); time.sleep(4)


# Core zones before 2019 (1 Dec 2026): the 2015–2018 year files were first filled from ENTSO-E A44
# (collect_spot_history.py; research-only licence). This job replaces each such year with the Energy-Charts / SMARD
# series (CC BY 4.0) when Energy-Charts serves it: Germany / Austria before delivery 1 Oct 2018 = the joint DE-AT-LU
# zone (same price in the DE-LU and AT files, as before). A year is replaced only if ≥ 95 % of its hours are served
# and the hours agree with the stored file (≥ 99 % within €0.5); otherwise the stored file stays and the log says why.
# Logs: counts and pass / fail only (public repository).
HIST_BZN = {"CH": ["CH"], "FR": ["FR"], "IT-North": ["IT-North", "IT-NORTH", "IT-Nord"],
            "DE-LU": ["DE-LU"], "AT": ["AT"]}
PRE_SPLIT_BZN = ["DE-AT-LU", "DE-AT"]
SPLIT_TS = 1538344800                      # 2018-10-01 00:00 CEST = 2018-09-30 22:00 UTC


def _ec_series(names, start, end):
    """First bidding-zone name Energy-Charts serves for [start, end); hourly means {unix_hour: price}."""
    for n in names:
        try:
            j = get(f"https://api.energy-charts.info/price?bzn={n}&start={start}&end={end}", tries=4).json()
        except Exception:
            time.sleep(3); continue
        ts, px = j.get("unix_seconds") or [], j.get("price") or []
        out = {}
        for t, p in zip(ts, px):
            if p is not None:
                out.setdefault(t - t % 3600, []).append(p)
        time.sleep(3)
        if out:
            return n, {t: sum(v) / len(v) for t, v in out.items()}, j.get("license_info")
    return None, {}, None


def _year_bounds(y):
    """Unix seconds of local (Europe/Zurich) 1 Jan y and 1 Jan y+1 (the year files' convention)."""
    from zoneinfo import ZoneInfo
    from datetime import datetime
    tz = ZoneInfo("Europe/Zurich")
    return int(datetime(y, 1, 1, tzinfo=tz).timestamp()), int(datetime(y + 1, 1, 1, tzinfo=tz).timestamp())


def _check_report(z, y, s, o):
    """Where an Energy-Charts year disagrees with the stored one: share agreeing (≤ €0.5) by month and the best whole-
    hour shift (−1, 0, +1) by month. Counts and shares only (public log)."""
    import time as _t
    by = {}
    for t in s:
        if t in o and o[t] is not None:
            m = _t.gmtime(t).tm_mon
            for lag in (-1, 0, 1):
                tt = t + 3600 * lag
                if tt in o and o[tt] is not None:
                    by.setdefault((m, lag), []).append(abs(s[t] - o[tt]) <= 0.5)
    rows = []
    for m in range(1, 13):
        sh = {lag: (sum(by[(m, lag)]) / len(by[(m, lag)]) if by.get((m, lag)) else 0) for lag in (-1, 0, 1)}
        best = max(sh, key=sh.get)
        rows.append(f"{m:02d}:{100 * sh[0]:.0f}%" + (f"(lag{best:+d}:{100 * sh[best]:.0f}%)" if best != 0 else ""))
    print(f"history spot {z} {y} agreement by month: " + " ".join(rows))


def spot_history(first_year=2015, last_year=2018):
    """See the comment above. env SPOT_HISTORY_CHECK=1: also write each disputed Energy-Charts year to
    spot_years_check/<zone>_<year>_ec.json (private data repo) and log the agreement by month and hour shift.
    env SPOT_HISTORY_REPLACE="<zone>_<year> ...": replace those years even if they disagree (after a manual check)."""
    cache = EC / "spot_years"
    check = os.environ.get("SPOT_HISTORY_CHECK") == "1"
    force = set(os.environ.get("SPOT_HISTORY_REPLACE", "").split())
    for z in ZONES:
        for y in range(first_year, last_year + 1):
            f = cache / f"{z}_{y}.json"
            old = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
            t0, t1 = _year_bounds(y)
            if old and "Energy-Charts" in str(old.get("source", "")):
                keep = [(t, p) for t, p in zip(old["unix_seconds"], old["price"]) if t0 <= t < t1]
                if len(keep) < len(old["unix_seconds"]):            # trim the extra day the API returns
                    old["unix_seconds"], old["price"] = [t for t, _ in keep], [p for _, p in keep]
                    f.write_text(json.dumps(old), encoding="utf-8")
                    print(f"history spot {z} {y}: Energy-Charts file trimmed to the year ({len(keep)} hours)")
                else:
                    print(f"history spot {z} {y}: already Energy-Charts, skipped")
                continue
            start, end = f"{y}-01-01", f"{y + 1}-01-01"
            if z in ("DE-LU", "AT") and y <= 2018:
                n1, a, lic = _ec_series(PRE_SPLIT_BZN, start, end)
                a = {t: p for t, p in a.items() if t < SPLIT_TS}
                n2, b, lic2 = _ec_series(HIST_BZN[z], start, end) if y == 2018 else (None, {}, None)
                b = {t: p for t, p in b.items() if t >= SPLIT_TS}
                s, names, lic = {**a, **b}, "+".join(x for x in (n1, n2) if x), lic or lic2
            else:
                names, s, lic = _ec_series(HIST_BZN[z], start, end)
            s = {t: p for t, p in s.items() if t0 <= t < t1}
            expected = 8784 if y % 4 == 0 else 8760
            if len(s) < 0.95 * expected:
                print(f"history spot {z} {y}: Energy-Charts serves {len(s)} of {expected} hours "
                      f"(bzn {names or 'none'}) -> stored file kept"); continue
            if old:
                o = dict(zip(old["unix_seconds"], old["price"]))
                both = [t for t in s if t in o and o[t] is not None]
                ok = sum(abs(s[t] - o[t]) <= 0.5 for t in both)
                share = ok / len(both) if both else 0
                if share < 0.99 and f"{z}_{y}" not in force:
                    print(f"history spot {z} {y}: {len(both)} common hours, only {100 * share:.1f} % agree "
                          f"-> stored file kept, check by hand")
                    if check:
                        _check_report(z, y, s, o)
                        cd = EC / "spot_years_check"; cd.mkdir(parents=True, exist_ok=True)
                        ts_ = sorted(s)
                        (cd / f"{z}_{y}_ec.json").write_text(json.dumps(
                            {"unix_seconds": ts_, "price": [round(s[t], 2) for t in ts_], "license_info": lic,
                             "source": f"Energy-Charts API, bzn {names} (check copy, not used by loaders)"}),
                            encoding="utf-8")
                    continue
            ts = sorted(s)
            f.write_text(json.dumps({"unix_seconds": ts, "price": [round(s[t], 2) for t in ts], "license_info": lic,
                                     "source": f"Energy-Charts API (SMARD / Bundesnetzagentur, CC BY 4.0), bzn {names}"}),
                         encoding="utf-8")
            print(f"history spot {z} {y}: replaced with Energy-Charts ({len(ts)} hours, bzn {names}, "
                  f"{'forced after a manual check' if f"{z}_{y}" in force else 'agrees with the stored file' if old else 'new file'})")


def bfe():
    d = ROOT / "bfe"; d.mkdir(parents=True, exist_ok=True)
    # BFE moved the file in Sep 2026; the old URL still answers but stopped at 28 Sep 2026
    r = get("https://www.bfe-ogd.ch/ogd17/ogd17_fuellungsgrad_speicherseen.csv")
    last = r.text.strip().splitlines()[-1].split(",")[0]
    print("bfe reservoirs: last week", last)
    if "TotalCH_speicherinhalt_gwh" not in r.text[:400]:
        raise RuntimeError("bfe reservoirs: unexpected file")
    (d / "reservoirs.csv").write_bytes(r.content)
    print("bfe reservoirs", f"{len(r.content) / 1e3:.0f} kB")


if __name__ == "__main__":
    jobs = {"futures": futures, "spot": spot, "bfe": bfe, "spot_ring": spot_ring, "spot_history": spot_history}
    todo = sys.argv[1:] or ["bfe", "futures", "spot", "spot_ring"]   # bfe first: not an Energy-Charts host
    for t in todo:
        if t not in jobs:
            sys.exit(f"unknown target {t!r}; choose from {list(jobs)}")
    # each target on its own (25 Dec 2026): a failing source (Energy-Charts 23-24 Dec) no longer stops the others
    failed = []
    for t in todo:
        print(f"== {t} ==")
        try:
            jobs[t]()
        except Exception as e:
            print(f"  FAILED {t}: {type(e).__name__}: {str(e)[:160]}")
            failed.append(t)
    print("done; data in", ROOT, "| failed:", " ".join(failed) or "none")
    sys.exit(1 if failed else 0)
