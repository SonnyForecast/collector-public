"""Time-zone checks of the daily data-quality job (checks/dq_check.py). Added 4 Dec 2026 (user: "are CET/CEST times
checked, is everything in UTC?").

Every stored series must be in UTC. Known failures this catches: ENTSO-E CH actual load 1 h late in 2021, 2022 and 2024
(vs Swissgrid), Energinet DK1 / DK2 missing the repeated hour on the October DST day, local time stored as UTC.

On the rows the job already reads (last VALUE_RECENT_D + VALUE_BASE_D days of each price / load / generation file):
  (a) offsets: every time string is UTC ("+00:00", "Z", or naive in a column named *_utc); any other offset is flagged.
  (b) DST days: a local day (Europe/Zurich) with a DST switch must hold 23 / 25 hours of rows (92 / 100 quarters) when
      the days around it are complete; a missing or doubled hour is local time converted wrongly.
  (c) alignment: the solar profile's centre (mean over the window, interval centres) must sit within SOLAR_TOL_H of
      solar noon at the zone's longitude (with the equation of time); prices and load are compared with a second copy
      (Energy-Charts prices, the europe/ load copy) by the hourly-change correlation at lags -2..+2 h.
      Actual load is also compared with the operator's own day-ahead load forecast in the same file, week by week over
      the last four weeks (added 24 Dec 2026): ENTSO-E published French actual load 1 h late from 21 Jul to 31 Oct 2023
      and in Feb - Mar 2024 in every copy, so a second copy shows nothing; the forecast does.
  (d) SDAC / EXAA delivery days: a hole in day-ahead prices must start and end on the CET / CEST day boundary (the
      auction's delivery day); a hole cut at UTC midnight points to a collector fetching UTC days.
Stdlib only. Public repo: summaries hold file names, times and counts, never values.
"""
import json
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

UTC = timezone.utc
CET = ZoneInfo("Europe/Berlin")          # SDAC delivery day and the zones' civil time (same rules as Zurich)

SOLAR_TOL_H = 0.75                       # a 1 h shift is clearly outside; profile noise and EoT error stay inside
LAG_GAIN = 0.10                          # a lag must beat lag 0 by this much (hourly-change correlation)
FC_LAG_GAIN = 0.05                       # same, actual load against its forecast over one week
SOLAR_MIN_MW = 5.0                       # mean solar below this (winter in the north): no timing test

# approximate longitude (deg E) of each zone's solar fleet / population centre
LON = {"AT": 14.5, "BE": 4.5, "BG": 25.5, "CH": 8.2, "CZ": 15.5, "DE_LU": 10.3, "DE": 10.3, "DK_1": 9.3, "DK_2": 12.0,
       "DK1": 9.3, "DK2": 12.0, "EE": 25.5, "ES": -3.7, "FI": 26.0, "FR": 2.5, "GR": 22.5, "HR": 16.4, "HU": 19.4,
       "IT_CALA": 16.3, "IT_CNOR": 11.5, "IT_CSUD": 13.5, "IT_NORTH": 10.0, "IT_SARD": 9.0, "IT_SICI": 14.0,
       "IT_SUD": 15.5, "LT": 24.0, "LV": 24.5, "NL": 5.5, "NO_1": 10.5, "NO_2": 7.5, "NO_3": 10.5, "NO_4": 17.0,
       "NO_5": 6.5, "PL": 19.2, "PT": -8.2, "RO": 25.0, "SE_1": 20.0, "SE_2": 16.5, "SE_3": 15.0, "SE_4": 14.0,
       "SI": 14.8, "SK": 19.5}
EC_NAME = {"AT": "AT", "BE": "BE", "CH": "CH", "CZ": "CZ", "DE_LU": "DE-LU", "DK_1": "DK1", "DK_2": "DK2", "FR": "FR",
           "IT_NORTH": "IT-North", "NL": "NL", "PL": "PL"}
GOOD_OFFSET = re.compile(r"(?:[+-]00:?00|Z)$")
OFFSET = re.compile(r"[+-]\d\d:?\d\d$")


def zone_of(rel):
    """Zone code from a data path, or None."""
    m = (re.search(r"europe/(?:gen|load|price|wsfc)_([A-Z]{2}(?:_[A-Z0-9]+)?)_\d{4}\.csv$", rel)
         or re.search(r"entsoe/(?:load|sdac|exaa)_([A-Z]{2}(?:_[A-Z0-9]+)?)(?:_\d{4})?\.csv$", rel)
         or re.search(r"prodex_(DK\d)_", rel) or re.search(r"fundamentals/gen_([a-z]{2})_", rel))
    return m.group(1).upper() if m else None


def offsets(path, tcol):
    """Count of time strings in the file with an offset other than UTC (whole file; strings only)."""
    if str(path).endswith(".json"):
        return 0
    import gzip
    raw = gzip.open(path, "rt", errors="replace") if str(path).endswith(".gz") else open(path, errors="replace")
    with raw as f:
        head = f.readline().strip().split(",")
        if tcol not in head:
            return 0
        i, n = head.index(tcol), 0
        for line in f:
            s = line.split(",")[i].strip() if line.count(",") >= i else ""
            if OFFSET.search(s) and not GOOD_OFFSET.search(s):
                n += 1
    return n


def dst_days(years):
    out = []
    for y in years:
        for m in (3, 10):
            d = datetime(y, m, 31)
            out.append((d - timedelta(days=(d.weekday() + 1) % 7)).date())
    return out


def step_min(ts):
    d = [int((b - a).total_seconds() // 60) for a, b in zip(ts, ts[1:]) if b > a]
    return max(set(d), key=d.count) if d else None


def dst_check(ts):
    """(b) [summary] for DST days whose local row count is wrong while the neighbouring days are complete."""
    st = step_min(ts)
    if st not in (15, 30, 60):
        return []
    per_h = 60 // st
    cnt = {}
    for t in ts:
        d = t.astimezone(CET).date()
        cnt[d] = cnt.get(d, 0) + 1
    out = []
    for d in dst_days(sorted({t.year for t in ts})):
        if d not in cnt:
            continue
        if any(cnt.get(d + timedelta(days=k)) != 24 * per_h for k in (-1, 1)):
            continue
        exp = (23 if d.month == 3 else 25) * per_h
        if cnt[d] != exp:
            out.append(f"DST day {d}: {cnt[d]} rows, expected {exp} ({'missing' if cnt[d] < exp else 'doubled'} "
                       f"local hour)")
    return out


def eot_h(day_of_year):
    """Equation of time in hours (sundial minus clock), +- 1 min accuracy."""
    b = 2 * math.pi * (day_of_year - 81) / 364
    return (9.87 * math.sin(2 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)) / 60


def solar_check(rows, cols, zone):
    """(c) [summary] if the solar profile's centre is off solar noon. rows = [(ts, {col: value})]."""
    lon = LON.get(zone)
    sc = [c for c in cols if c.lower().startswith("solar")]
    if lon is None or not sc:
        return []
    c = sc[0]
    pts = [(t, d[c]) for t, d in rows if d.get(c) is not None]
    if len(pts) < 24 * 20:
        return []
    st = step_min([t for t, _ in pts]) or 60
    if sum(max(v, 0) for _, v in pts) / len(pts) < SOLAR_MIN_MW:
        return []
    num = den = 0.0
    exp_num = 0.0
    for t, v in pts:
        v = max(v, 0.0)
        h = t.hour + t.minute / 60 + st / 120          # interval centre
        num += h * v
        den += v
        exp_num += (12 - lon / 15 - eot_h(t.timetuple().tm_yday)) * v
    if den <= 0:
        return []
    centre, expect = num / den, exp_num / den
    if abs(centre - expect) > SOLAR_TOL_H:
        return [f"{c}: profile centre {centre:.1f} UTC, solar noon {expect:.1f} UTC ({centre - expect:+.1f} h; "
                f"local time stored as UTC?)"]
    return []


def hourly(rows, col):
    acc = {}
    for t, d in rows:
        v = d.get(col)
        if v is None:
            continue
        h = t.replace(minute=0, second=0)
        s, n = acc.get(h, (0.0, 0))
        acc[h] = (s + v, n + 1)
    return {h: s / n for h, (s, n) in acc.items()}


def corr(xs, ys):
    n = len(xs)
    if n < 48:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    return sxy / math.sqrt(sxx * syy) if sxx > 0 and syy > 0 else None


def best_lag(a, b, maxlag=2):
    """Lag (h) of b against a with the highest hourly-change correlation, and the gain over lag 0."""
    da = {h: a[h] - a[h - timedelta(hours=1)] for h in a if h - timedelta(hours=1) in a}
    db = {h: b[h] - b[h - timedelta(hours=1)] for h in b if h - timedelta(hours=1) in b}
    res = {}
    for lag in range(-maxlag, maxlag + 1):
        keys = [h for h in da if h + timedelta(hours=lag) in db]
        r = corr([da[h] for h in keys], [db[h + timedelta(hours=lag)] for h in keys])
        if r is not None:
            res[lag] = r
    if 0 not in res:
        return None
    lag = max(res, key=res.get)
    return lag, res[lag] - res[0]


def reference(rel, data, since):
    """(name, {hour: value}) of a second copy of the same series, or None."""
    zone = zone_of(rel)
    m = re.match(r"entsoe/(?:europe/price_[A-Z_0-9]+_\d{4}|sdac_[A-Z_]+)\.csv$", rel)
    if m and zone in EC_NAME:
        vals = {}
        for f in sorted(Path(data, "energy_charts", "spot_years").glob(f"{EC_NAME[zone]}_*.json")):
            if int(f.stem.rsplit("_", 1)[1]) < since.year:
                continue
            j = json.loads(f.read_text(encoding="utf-8"))
            for t, v in zip(j.get("unix_seconds") or [], j.get("price") or []):
                if v is None:
                    continue
                t = datetime.fromtimestamp(t, UTC)
                if t >= since:
                    h = t.replace(minute=0)
                    s, n = vals.get(h, (0.0, 0))
                    vals[h] = (s + v, n + 1)
        return "Energy-Charts prices", {h: s / n for h, (s, n) in vals.items()}
    m = re.match(r"entsoe/load_([A-Z]{2}(?:_[A-Z0-9]+)?)_(\d{4})\.csv$", rel)
    if m:
        # CH: Swissgrid's own total load where it exists (the ENTSO-E copies share the source's shifts)
        if m.group(1) == "CH":
            vals = csv_hourly(sorted(Path(data, "swissgrid").glob("ch_load_*.csv")), "total_mw", since)
            if len(vals) >= 24 * 20:
                return "Swissgrid total load", vals
        f = Path(data, "entsoe", "europe", f"load_{m.group(1)}_{m.group(2)}.csv")
        if f.exists():
            return "ENTSO-E europe/ load copy", csv_hourly([f], "actual_mw", since)
    return None


def csv_hourly(files, col, since):
    import csv
    vals = {}
    for f in files:
        with open(f, encoding="utf-8") as h:
            for r in csv.DictReader(h):
                try:
                    t = datetime.fromisoformat(r["ts_utc"].replace("Z", "+00:00"))
                    v = float(r[col])
                except (ValueError, KeyError, TypeError):
                    continue
                if t >= since:
                    k = t.replace(minute=0)
                    s, n = vals.get(k, (0.0, 0))
                    vals[k] = (s + v, n + 1)
    return {h: s / n for h, (s, n) in vals.items()}


def lag_check(rows, cols, rel, data, since):
    """(c) [summary] if the series is shifted against a second copy."""
    ref = reference(rel, data, since)
    if not ref:
        return []
    col = "actual_mw" if "actual_mw" in cols else next((c for c in cols if re.search(r"price|eur_mwh", c, re.I)), None)
    if not col:
        return []
    r = best_lag(ref[1], hourly(rows, col))
    if r and r[0] != 0 and r[1] > LAG_GAIN:
        return [f"{col}: {r[0]:+d} h against the {ref[0]} (local time stored as UTC?)"]
    return []


def forecast_lag_check(rows, cols, now, weeks=4):
    """(c) [summary] if actual load runs early / late against the day-ahead load forecast in >= 2 of the last weeks.
    One week alone can be noise (holidays, a poor forecast); a wrong hour at the source stays for weeks."""
    if "actual_mw" not in cols or "forecast_mw" not in cols:
        return []
    act, fc = hourly(rows, "actual_mw"), hourly(rows, "forecast_mw")
    lags = []
    for w in range(weeks):
        a, b = now - timedelta(days=7 * (w + 1)), now - timedelta(days=7 * w)
        r = best_lag({h: v for h, v in fc.items() if a <= h < b}, {h: v for h, v in act.items() if a <= h < b})
        if r and r[0] != 0 and r[1] > FC_LAG_GAIN:
            lags.append(r[0])
    for lag in sorted(set(lags)):
        if lags.count(lag) >= 2:
            return [f"actual_mw: {lag:+d} h against the day-ahead load forecast in {lags.count(lag)} of the last "
                    f"{weeks} weeks (published under the wrong hour?)"]
    return []


def delivery_day_check(rows, cols, rel):
    """(d) [summary] for day-ahead price holes that do not start / end on the CET delivery-day boundary."""
    if not re.match(r"entsoe/(sdac|exaa)_", rel):
        return []
    col = next((c for c in cols if re.search(r"price|eur_mwh", c, re.I)), None)
    ts = [t for t, d in rows if d.get(col) is not None]
    st = step_min(ts) or 60
    bad = []
    for a, b in zip(ts, ts[1:]):
        if (b - a) <= timedelta(hours=3):
            continue
        end_prev = (a + timedelta(minutes=st)).astimezone(CET)
        start_next = b.astimezone(CET)
        if (end_prev.hour, end_prev.minute) != (0, 0) or (start_next.hour, start_next.minute) != (0, 0):
            bad.append(a)
    if bad:
        return [f"{len(bad)} price hole(s) not on the CET delivery-day boundary, first after "
                f"{min(bad):%Y-%m-%d %H:%M} UTC (collector fetching UTC days?)"]
    return []


def time_checks(path, tcol, rel, rows, cols, data, since):
    """All checks above for one file: [(kind, key, summary)] with kind "timezone"."""
    out = []
    n = offsets(path, tcol)
    if n:
        out.append(("timezone", "offset", f"{n} timestamps with a non-UTC offset in {tcol}"))
    ts = sorted({t for t, _ in rows})
    out += [("timezone", "dst", s) for s in dst_check(ts)]
    zone = zone_of(rel)
    if zone:
        out += [("timezone", "solar", s) for s in solar_check(rows, cols, zone)]
    out += [("timezone", "lag", s) for s in lag_check(rows, cols, rel, data, since)]
    if ts:
        out += [("timezone", "lag_forecast", s) for s in forecast_lag_check(rows, cols, ts[-1])]
    out += [("timezone", "delivery_day", s) for s in delivery_day_check(rows, cols, rel)]
    return out
