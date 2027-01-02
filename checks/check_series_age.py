#!/usr/bin/env python3
"""Last-timestamp age check for every scheduled data series in the private HPFC-data repo (data/).

Moved 1 Dec 2026 from HPFC-data to collector-public:
HPFC-data is written by collector workflows only. Runs daily in `series_age.yml`, which checks out HPFC-data read-only
and sets DATA_ROOT. This repository is public: the output holds series names, timestamps and ages only, never values.

A green collector run does not prove fresh data (GFS lesson, 21 Nov 2026; DK_1 generation silently stopped on 4 Nov
2026). This check reads the files themselves: for each series it finds the newest file, the latest timestamp that has
a value, and compares its age with a limit set from the collector's schedule and publication delay. It also looks for
holes inside the recent window of hourly series (a collector that stores some hours but not others).

One series = one file stem with the year / month removed (e.g. entsoe/europe/gen_DK_1_<year>.csv), so a single
stale zone or weather point is reported by name. Stdlib only (the health workflow has no pandas).

    python3 check_series_age.py [--now 2026-12-02T09:40] [--table]     # --table prints every series with its age

Limits: `lag_h` = maximum hours between the latest timestamp with a value and the check time (negative ages are
forecasts reaching into the future: fine). `gap_h` = largest hole allowed between consecutive timestamps within the
last `window_d` days (None = no hole check). Collected one-off histories (2015–2021 weather, OMIE, outages split by
year before the current year) are not listed: they do not change.
"""
import csv
import glob
import gzip
import io
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import os

ROOT = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
DATA = ROOT / "data"
UTC = timezone.utc
DATE_TOKEN = re.compile(r"_?(?:19|20)\d\d(?:-\d\d)?(?=[._/])|(?<=/)(?:19|20)\d\d(?:-\d\d)?(?=/)")

# (label, glob under data/, time column, value column or None = any value in the row, lag_h, gap_h, window_d)
# time column "unix_seconds" = Energy-Charts JSON. Ages are measured at the morning check (09:40 UTC); limits =
# cadence + publication delay + ~1 day, because GitHub crons often start hours late. The RTE signal log is not listed:
# it records changes only, so its age says nothing about the collector.
SERIES = [
    # prices
    ("day-ahead prices (Energy-Charts, 11 zones)", "energy_charts/spot_years/*.json", "unix_seconds", None, 36, 2, 14),
    ("day-ahead prices (Energy-Charts, HPFC set)", "energy_charts/ec_spot_*.json", "unix_seconds", None, 8 * 24 + 36, None, 0),
    ("SDAC day-ahead prices (ENTSO-E)", "entsoe/sdac_*.csv", "ts_utc", "price_eur_mwh", 36, 2, 14),
    ("EXAA prices (ENTSO-E)", "entsoe/exaa_*.csv", "ts_utc", "price_eur_mwh", 36, 2, 14),
    # Europe files: rivers_europe.yml refreshes them on Saturdays only (plus data-quality re-fetches): weekly cadence
    # + 36 h (9 Dec 2026; 84 h turned the check red mid-week, e.g. BG 5-8 Dec). Daily refresh = input audit P6.
    ("day-ahead prices Europe (ENTSO-E)", "entsoe/europe/price_*.csv", "ts_utc", None, 8 * 24 + 36, 2, 14),
    # fundamentals
    ("generation (Energy-Charts)", "energy_charts/fundamentals/gen_*.csv.gz", "ts_utc", None, 48, 2, 14),
    ("load forecast (ENTSO-E)", "entsoe/load_*.csv", "ts_utc", "forecast_mw", 36, 2, 14),
    ("actual load (ENTSO-E)", "entsoe/load_*.csv", "ts_utc", "actual_mw", 48, 2, 14),
    ("week-ahead load (ENTSO-E)", "entsoe/load_weekahead_*.csv", "ts_utc", None, 48, None, 0),   # daily since 6 Dec 2026
    ("physical flows CH (ENTSO-E)", "entsoe/flows_ch_*.csv", "ts_utc", None, 120, 3, 14),
    ("DK1 / DK2 load from production + exchange (Energinet, backup)", "energinet/balance_*.csv", "ts_utc",
     "load_est_mw", 48, 3, 14),
    ("NTC CH (ENTSO-E)", "entsoe/ntc_ch_*.csv", "ts_utc", None, 48, None, 0),   # daily 10:20 input of the 10:55 shadow since 5 Dec 2026
    ("generation Europe (ENTSO-E)", "entsoe/europe/gen_*.csv", "ts_utc", None, 8 * 24 + 36, 6, 14),
    ("DK1 / DK2 generation (Energinet)", "energinet/prodex_*.csv", "ts_utc", None, 36, 3, 14),
    ("load Europe (ENTSO-E)", "entsoe/europe/load_*.csv", "ts_utc", None, 8 * 24 + 36, 6, 14),
    ("outage messages (ENTSO-E)", "entsoe/outages_*.csv.gz", "created_utc", None, 72, None, 0),
    ("reservoirs (ENTSO-E, weekly)", "entsoe/reservoirs_*.csv", "week_start_utc", None, 35 * 24, None, 0),
    ("reservoirs (BFE, weekly)", "bfe/reservoirs.csv", "Datum", None, 16 * 24, None, 0),
    ("Swissgrid load (monthly files)", "swissgrid/ch_load_*.csv", "ts_utc", None, 70 * 24, None, 0),
    ("MaStR PV fleet (monthly)", "mastr/solar_capacity_monthly.csv", "month", None, 70 * 24, None, 0),
    # weather (init / issue time, not valid time)
    ("ECMWF ENS history (points / regions)", "weather_fc/history_ens/*/*/*.csv.gz", "init_utc", None, 72, None, 0),
    ("ECMWF ENS ring (points / regions)", "weather_fc/history_ens_ring/*/*/*.csv.gz", "init_utc", None, 72, None, 0),
    ("GFS history", "weather_fc/history_gfs/*.csv.gz", "init_utc", None, 72, None, 0),
    ("ECMWF IFS previous runs (Open-Meteo)", "weather_fc/history/*.csv.gz", "time_utc", None, 60, 2, 14),
    ("ICON previous runs (Open-Meteo)", "weather_fc/history_icon/*.csv.gz", "time_utc", None, 60, 2, 14),
    ("fresh-run availability log", "weather_fc/availability/*.csv", "check_utc", None, 36, None, 0),
    ("ICON-EU history (dynamical.org)", "weather_fc/history_icon_eu/*/*.csv.gz", "init_utc", None, 72, None, 0),
    ("TSO wind/solar forecast snapshots (ENTSO-E)", "entsoe/wsfc_snapshots/*.csv.gz", "fetch_utc", None, 36, None, 0),
    ("live weather snapshots", "weather_fc/live/*/*.csv.gz", "fetched_utc", None, 36, None, 0),
    # side source of hires_weather.yml, whose run no longer turns red when AEMET fails (1 Jan 2027): watched here
    ("AEMET town forecasts (Spain)", "weather_fc/history_aemet/*/*.csv.gz", "issued_utc", None, 48, None, 0),
    # France, rivers
    # these two files are rewritten only by rte.yml history mode (Saturdays 04:41 UTC + manual runs), not by the
    # hourly snapshots: weekly cadence + 36 h (4 Dec 2026; was 72 / 84 h, red every Tue-Fri by design)
    ("RTE eCO2mix load + forecast", "rte/eco2mix_load_fc.csv.gz", "ts_utc", "consumption", 8 * 24 + 36, None, 0),
    ("Tempo colours (Jour Tempo)", "rte/tempo_jourtempo.csv", "date", None, 8 * 24 + 36, None, 0),
    ("GloFAS discharge", "rivers/glofas_discharge_daily.csv", "date", None, 84, None, 0),
    ("Rhine gauges (Pegelonline)", "rivers/pegelonline_w_daily.csv", "date", None, 108, None, 0),
    # Spain / Portugal (31 Dec 2026). OMIE day-ahead is fetched once a day after ~12:20 UTC for the next day, so the
    # newest delivery day is today or tomorrow. The continuous rounds file is pushed only when OMIE's own file
    # changes (it can stand still for hours), so it is checked on fetch time with a two-day limit.
    ("OMIE day-ahead prices ES / PT", "omie/prices.csv.gz", "day", "price_es", 36, None, 0),
    ("OMIE curve features", "omie/curve_features*.csv", "day", None, 36, None, 0),
    ("OMIE continuous rounds (fetch time)", "omie/continuous_rounds/*.csv.gz", "fetched_utc", None, 48, None, 0),
    ("first-published TSO forecasts (ENTSO-E)", "entsoe/first_seen/*.csv.gz", "fetched_utc", None, 36, None, 0),
    # gas: THE stores the gas day that ended at 06:00 UTC by ~06:00, MIBGAS yesterday's trade date by ~05:00 UTC,
    # weekends too; newest day is ~34 h old at the morning check, limit = one missed day + late cron
    ("THE VTP gas day", "gas/the_vtp.csv.gz", "gas_day", None, 60, None, 0),
    ("MIBGAS PVB trade date", "gas/mibgas_pvb.csv.gz", "trade_date", None, 60, None, 0),
    # backup of the ENTSO-E DE_LU load forecast (1 Jan 2027); newest value = end of tomorrow once published
    ("DE load forecast (SMARD, backup)", "smard/load_forecast/DE_*.csv.gz", "ts_utc", "forecast_mw", 36, None, 0),
]
# known source gaps (checked against an independent ENTSO-E copy, 1 Dec 2026): (series name, from, to, reason).
# A stale series or a hole inside [from, to] is reported as a note, not a problem. Remove an entry when it is resolved.
KNOWN = [
    ("weather_fc/history_aemet/es_andalucia/.csv.gz", "2026-12-31", "2027-01-16", "AEMET town list not served since 31 Dec 2026 (side source); re-check 16 Jan"),
    ("weather_fc/history_aemet/es_aragon/.csv.gz", "2026-12-31", "2027-01-16", "AEMET town list not served since 31 Dec 2026 (side source); re-check 16 Jan"),
    ("weather_fc/history_aemet/es_castilla_leon/.csv.gz", "2026-12-31", "2027-01-16", "AEMET town list not served since 31 Dec 2026 (side source); re-check 16 Jan"),
    ("weather_fc/history_aemet/es_castilla_mancha/.csv.gz", "2026-12-31", "2027-01-16", "AEMET town list not served since 31 Dec 2026 (side source); re-check 16 Jan"),
    ("weather_fc/history_aemet/es_cataluna/.csv.gz", "2026-12-31", "2027-01-16", "AEMET town list not served since 31 Dec 2026 (side source); re-check 16 Jan"),
    ("weather_fc/history_aemet/es_extremadura/.csv.gz", "2026-12-31", "2027-01-16", "AEMET town list not served since 31 Dec 2026 (side source); re-check 16 Jan"),
    ("weather_fc/history_aemet/es_galicia/.csv.gz", "2026-12-31", "2027-01-16", "AEMET town list not served since 31 Dec 2026 (side source); re-check 16 Jan"),
    ("weather_fc/history_aemet/es_madrid/.csv.gz", "2026-12-31", "2027-01-16", "AEMET town list not served since 31 Dec 2026 (side source); re-check 16 Jan"),
    ("weather_fc/history_aemet/es_valencia/.csv.gz", "2026-12-31", "2027-01-16", "AEMET town list not served since 31 Dec 2026 (side source); re-check 16 Jan"),
    ("gen_DK_1", "2026-11-04", None, "ENTSO-E stopped publishing DK_1 generation; backup data/energinet/prodex_DK1"),
    ("gen_DK_2", "2026-11-04", None, "ENTSO-E stopped publishing DK_2 generation (4 Nov 07:45 UTC, same as DK_1; user 4 Dec); backup data/energinet/prodex_DK2"),
    ("price_FR", "2026-11-20", "2026-11-22", "21 Nov empty at the source (Energy-Charts and ENTSO-E)"),
    ("price_NL", "2026-11-20", "2026-11-22", "21 Nov empty at the source"),
    ("price_HU", "2026-11-20", "2026-11-22", "21 Nov empty at the source"),
    ("price_SK", "2026-11-20", "2026-11-22", "21 Nov empty at the source"),
    ("sdac_FR", "2026-11-20", "2026-11-22", "21 Nov empty at the source (ENTSO-E)"),
    ("sdac_DE_LU", "2026-11-20", "2026-11-22", "21 Nov empty at the source (ENTSO-E)"),
    ("FR", "2026-11-20", "2026-11-22", "21 Nov empty at the source (Energy-Charts)"),
    ("NL", "2026-11-20", "2026-11-22", "21 Nov empty at the source (Energy-Charts)"),
    ("gen_IT_NORTH", "2026-11-19", "2026-11-20", "19 Nov 10–22 UTC empty at the source"),
    ("price_GR", "2026-11-20", "2026-11-22", "21 Nov empty at the source (ENTSO-E copy checked 4 Dec)"),
    ("price_HR", "2026-11-20", "2026-11-22", "21 Nov empty at the source (ENTSO-E copy checked 4 Dec)"),
    ("price_RO", "2026-11-20", "2026-11-22", "21 Nov empty at the source (ENTSO-E copy checked 4 Dec)"),
    ("load_DK_1", "2026-12-02", "2026-12-02", "actual load 2 Dec 19-21 UTC empty at the source (ENTSO-E copy checked 4 Dec)"),
    ("load_DK_2", "2026-12-02", "2026-12-02", "actual load 2 Dec 19-21 UTC empty at the source (ENTSO-E copy checked 4 Dec)"),
    ("price_DE_LU", "2026-12-18", "2026-12-19", "19 Dec delivery day empty at the source (independent ENTSO-E copy checked 20 Dec; collector re-fetch 20 Dec same)"),
    ("price_NL", "2026-12-18", "2026-12-19", "19 Dec delivery day empty at the source (independent ENTSO-E copy checked 20 Dec; collector re-fetch 20 Dec same)"),
    ("price_GR", "2026-12-18", "2026-12-19", "19 Dec delivery day empty at the source (independent ENTSO-E copy checked 20 Dec; collector re-fetch 20 Dec same)"),
    ("price_HR", "2026-12-18", "2026-12-19", "19 Dec delivery day empty at the source (independent ENTSO-E copy checked 20 Dec; collector re-fetch 20 Dec same)"),
    ("price_HU", "2026-12-18", "2026-12-19", "19 Dec delivery day empty at the source (independent ENTSO-E copy checked 20 Dec; collector re-fetch 20 Dec same)"),
    ("price_RO", "2026-12-18", "2026-12-19", "19 Dec delivery day empty at the source (independent ENTSO-E copy checked 20 Dec; collector re-fetch 20 Dec same)"),
    ("price_SK", "2026-12-18", "2026-12-19", "19 Dec delivery day empty at the source (independent ENTSO-E copy checked 20 Dec; collector re-fetch 20 Dec same)"),
    ("sdac_DE_LU", "2026-12-18", "2026-12-19", "19 Dec delivery day empty at the source (independent ENTSO-E copy checked 20 Dec; collector re-fetch 20 Dec same)"),
    ("NL", "2026-12-18", "2026-12-19", "19 Dec delivery day empty at the source (Energy-Charts; ENTSO-E has the same hole)"),
    ("load_NL", "2026-12-18", "2026-12-19", "actual load 18 Dec 12 UTC - 19 Dec 13 UTC empty at the source (independent ENTSO-E copy checked 20 Dec)"),
    ("gen_DE_AMPRION", "2026-12-21", None, "one-off control-area file from a single run on 21 Dec 2026 (not scheduled); kept, not refreshed"),
    ("gen_DE_TENNET", "2026-12-21", None, "one-off control-area file from a single run on 21 Dec 2026 (not scheduled); kept, not refreshed"),
    ("gen_DE_50HZ", "2026-12-21", None, "one-off control-area file from a single run on 21 Dec 2026 (not scheduled); kept, not refreshed"),
    ("gen_DE_TRANSNETBW", "2026-12-21", None, "one-off control-area file from a single run on 21 Dec 2026 (not scheduled); kept, not refreshed"),
]


# backup sources (4 Dec 2026): a HOLE (not staleness) in these series is a note, not a problem, when the
# backup file has a value for every hour of it. (series name, backup glob with {year}, backup value column)
BACKUP = {
    # 5 Dec 2026: load derived from Energinet production + net imports (collect_energinet.py --balance); the
    # ElectricityBalanceNonv load files end 6 Jan 2026. Vs ENTSO-E (24 Nov - 5 Dec): DK2 99 % of hours within 5 %;
    # DK1 runs ~300 MW high (readers subtract the median difference of the previous 7 days: MAE 159 MW, ~5 %).
    "load_DK_1": ("energinet/balance_DK1_{year}.csv", "load_est_mw"),
    "load_DK_2": ("energinet/balance_DK2_{year}.csv", "load_est_mw"),
}


def backup_covers(name, a, b):
    """True if the backup of `name` has a value in every hour strictly between a and b (the hole)."""
    bk = BACKUP.get(name)
    if not bk:
        return False
    need = set()
    t = a.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    while t < b:
        need.add(t)
        t += timedelta(hours=1)
    if not need:
        return False
    have = set()
    for y in sorted({x.year for x in need}):
        f = DATA / bk[0].format(year=y)
        if not f.exists():
            return False
        with open(f, encoding="utf-8") as h:
            r = csv.DictReader(h)
            for row in r:
                if (row.get(bk[1]) or "").strip() not in ("", "nan"):
                    ts = parse_ts(row["ts_utc"])
                    if ts in need:
                        have.add(ts)
    return need <= have


def known(name, a, b=None):
    """Reason if `name` (series name) has a known source gap covering a (and b), else None. With b (a hole), a backup
    source that has every hour of the hole also counts."""
    if b is not None and backup_covers(name, a, b):
        return f"hole filled by the backup {BACKUP[name][0].split('/')[0]} file"
    for n, f, t, why in KNOWN:
        if n != name:
            continue
        f = datetime.fromisoformat(f).replace(tzinfo=UTC)
        t = datetime.fromisoformat(t).replace(tzinfo=UTC) if t else None
        if a >= f - timedelta(days=1) and (t is None or (b or a) <= t + timedelta(days=1)):
            return why
    return None


# globs whose files are snapshots of ONE series (the newest file by name counts)
SINGLE = {"weather_fc/live/*/*.csv.gz"}
# glob matches that belong to another series
EXCLUDE = {"entsoe/load_*.csv": re.compile(r"load_weekahead_"),
           # since 1 Dec 2026 DE_LU / IT_NORTH / AT outages arrive daily in outages_live_<zone> (checked as its own
           # series), CH / FR daily in outages_<zone>.csv.gz; the per-year files of every zone (CH / FR too since
           # 10 Dec 2026) are only rebuilt by outages_history.yml, so their age says nothing
           # outages_live_PT holds only a few messages, so the age of its newest message says nothing either
           # (31 Dec 2026); outages_live_ES stays in
           "entsoe/outages_*.csv.gz": re.compile(r"outages_[A-Z][A-Z0-9_]*_(19|20)\d\d\.|outages_live_PT\.")}


def parse_ts(s):
    """Timestamps as stored in data/: unix seconds, ISO with or without T / Z / offset, dates, months."""
    s = s.strip()
    if not s:
        return None
    if re.fullmatch(r"\d{9,11}(\.\d+)?", s):
        return datetime.fromtimestamp(float(s), UTC)
    s = s.replace("T", " ").replace("Z", "")
    m = re.match(r"(\d{4})-(\d\d)(?:-(\d\d))?(?: (\d\d):(\d\d))?", s)
    if not m:
        return None
    y, mo, d, h, mi = m.groups()
    return datetime(int(y), int(mo), int(d or 1), int(h or 0), int(mi or 0), tzinfo=UTC)


def stem_of(rel):
    return DATE_TOKEN.sub("", rel)


def newest_files(pattern):
    """{series stem: newest file} for a glob under data/ (newest = last by name, names carry year / month)."""
    out = {}
    excl = EXCLUDE.get(pattern)
    for p in sorted(glob.glob(str(DATA / pattern))):
        rel = Path(p).relative_to(DATA).as_posix()
        if excl and excl.search(rel):
            continue
        out[pattern if pattern in SINGLE else stem_of(rel)] = p
    return out


def previous_files(pattern):
    """{series stem: second-newest file} for a glob under data/: the file before the newest of a stem split by year or
    month (e.g. CH_2026.json before CH_2027.json). The hole check reads it too, so a hole at the turn of the file
    (1 Jan 2027: the 2026 file ended 28 Dec, the 2027 file started 1 Jan) is seen."""
    seen, out = {}, {}
    excl = EXCLUDE.get(pattern)
    if pattern in SINGLE:
        return out
    for p in sorted(glob.glob(str(DATA / pattern))):
        rel = Path(p).relative_to(DATA).as_posix()
        if excl and excl.search(rel):
            continue
        st = stem_of(rel)
        if st in seen:
            out[st] = seen[st]
        seen[st] = p
    return out


def recent_across(path, prev, tcol, vcol, since):
    """timestamps() of the newest file, with the recent timestamps of the file before it added (hole check only)."""
    last, recent = timestamps(path, tcol, vcol, since)
    if prev:
        try:
            _, r0 = timestamps(prev, tcol, vcol, since)
        except (OSError, KeyError, ValueError, EOFError):
            r0 = []
        if r0:
            recent = sorted(set(r0) | set(recent))
    return last, recent


def timestamps(path, tcol, vcol, since):
    """Latest timestamp with a value, and all timestamps with a value after `since` (sorted)."""
    if path.endswith(".json"):
        j = json.loads(Path(path).read_text(encoding="utf-8"))
        ts, vals = j.get("unix_seconds") or [], j.get("price") or j.get("data") or [None] * len(j.get("unix_seconds") or [])
        pts = [datetime.fromtimestamp(t, UTC) for t, v in zip(ts, vals) if v is not None]
    else:
        raw = gzip.open(path, "rb").read() if path.endswith(".gz") else Path(path).read_bytes()
        lines = [x for x in raw.decode("utf-8", errors="replace").splitlines() if x and not x.startswith("#")]
        if not lines:
            return None, []
        head = next(csv.reader([lines[0]]))
        if tcol not in head:
            raise KeyError(f"no column {tcol}")
        ti, vi = head.index(tcol), (head.index(vcol) if vcol and vcol in head else None)
        pts = []
        for row in csv.reader(lines[1:]):
            if len(row) <= ti:
                continue
            if vi is not None:
                if len(row) <= vi or row[vi].strip() in ("", "nan", "NaN"):
                    continue
            elif not any(c.strip() not in ("", "nan", "NaN") for i, c in enumerate(row) if i != ti):
                continue
            t = parse_ts(row[ti])
            if t:
                pts.append(t)
    if not pts:
        return None, []
    pts = sorted(set(pts))
    return pts[-1], [t for t in pts if t >= since]


def reported(now):
    """Problems the daily data-quality check (dq_check.py) already holds in quality/dq_state.json since more than
    20 h: they are in the daily review and in dq_report.json, so they no longer turn this check red (user card
    1 Jan 2027, "red only for new problems"). Missing or unreadable state = nothing reported."""
    try:
        st = json.loads((ROOT / "quality" / "dq_state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for pid, v in st.items():
        t = parse_ts(str(v.get("first_seen", "")))
        if t and (now - t).total_seconds() > 20 * 3600:
            out[pid] = t
    return out


def check_series(now, table=False):
    problems, notes, rows = [], [], []
    old = reported(now)
    for label, pattern, tcol, vcol, lag_h, gap_h, window_d in SERIES:
        files = newest_files(pattern)
        if not files:
            problems.append(f"{label}: no file matches data/{pattern}")
            continue
        prevs = previous_files(pattern) if gap_h else {}
        stale, holes, worst = [], [], None
        for stem, path in files.items():
            name = stem.split("/")[-1].replace(".csv.gz", "").replace(".csv", "").replace(".json", "").strip("_") or stem
            if stem in SINGLE:
                name = "newest snapshot"
            elif "/points/" in stem or "/regions/" in stem:
                name = "/".join(stem.split("/")[-3:-1]) if stem.count("/") >= 3 else name
            try:
                last, recent = recent_across(path, prevs.get(stem), tcol, vcol, now - timedelta(days=window_d or 0))
            except (OSError, KeyError, ValueError, EOFError) as e:
                problems.append(f"{label}: {stem} not readable ({type(e).__name__}: {str(e)[:80]})")
                continue
            if last is None:
                pid = f"stale:{stem}" + (f"#{vcol}" if vcol else "")
                if pid in old:
                    notes.append(f"{label}: {name} no rows with a value (in the data-quality report since "
                                 f"{old[pid]:%Y-%m-%d})")
                else:
                    stale.append(f"{name} (no rows with a value)")
                continue
            age = (now - last).total_seconds() / 3600
            worst = age if worst is None else max(worst, age)
            rows.append((label, stem, last.strftime("%Y-%m-%d %H:%M"), round(age, 1), lag_h))
            if age > lag_h:
                why = known(name, last)
                pid = f"stale:{stem}" + (f"#{vcol}" if vcol else "")
                if why:
                    notes.append(f"{label}: {name} stale since {last:%Y-%m-%d} (known: {why})")
                elif pid in old:
                    notes.append(f"{label}: {name} stale since {last:%Y-%m-%d} (in the data-quality report since "
                                 f"{old[pid]:%Y-%m-%d})")
                else:
                    stale.append(f"{name} {last:%Y-%m-%d %H:%M} UTC ({age / 24:.1f} days old)")
            if gap_h and len(recent) > 1:
                big = [(a, b) for a, b in zip(recent, recent[1:]) if (b - a).total_seconds() / 3600 > gap_h
                       and not known(name, a, b)]
                if big:
                    a, b = max(big, key=lambda x: x[1] - x[0])
                    holes.append(f"{name} {a:%m-%d %H:%M} → {b:%m-%d %H:%M} ({len(big)} hole(s))")
        if stale:
            problems.append(f"{label}: stale beyond {lag_h / 24:.1f} days: " + "; ".join(stale[:8])
                            + (f" … +{len(stale) - 8} more" if len(stale) > 8 else ""))
        if holes:
            problems.append(f"{label}: holes > {gap_h} h in the last {window_d} days: " + "; ".join(holes[:6])
                            + (f" … +{len(holes) - 6} more" if len(holes) > 6 else ""))
        if not stale and not holes and worst is not None:
            notes.append(f"{label}: {len(files)} series, oldest last value {worst:.0f} h ago (limit {lag_h} h)")
    if table:
        print(f"{'series':58s} {'last value (UTC)':17s} {'age_h':>7s} {'limit':>6s}")
        for label, stem, last, age, lim in rows:
            print(f"{stem[:58]:58s} {last:17s} {age:7.1f} {lim:6d}{'  STALE' if age > lim else ''}")
    return problems, notes


if __name__ == "__main__":
    a = sys.argv[1:]
    now = (datetime.fromisoformat(a[a.index("--now") + 1]).replace(tzinfo=UTC) if "--now" in a
           else datetime.now(UTC))
    p, n = check_series(now, table="--table" in a)
    print("\n".join([f"PROBLEM {x}" for x in p] + [f"ok      {x}" for x in n]))
    sys.exit(1 if p else 0)
