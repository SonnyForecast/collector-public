#!/usr/bin/env python3
"""Release-time probe (23 Dec 2026; ends by itself 10 Jan 2027).

For sources whose logs only show when the collector looked, this checks the source every few
minutes inside its window and logs when a value for the target first appears, together with the last check before
that (so each time comes with its real uncertainty):
    data/release_probe/<yyyy-mm>.csv   probe, key, target, first_seen_utc, last_not_seen_utc, checks_before
last_not_seen_utc empty = it was already there at the first check of the window (released before first_seen_utc).
Nothing else is stored (no values). Logs print probe names, counts and times only.

Probes (Zurich local times; D = tomorrow):
    loadfc       ENTSO-E A65/A01 load forecast for D, CH DE_LU FR IT_NORTH AT      every 5 min  05:00-10:30
    ntc          ENTSO-E A61 day-ahead capacity for D, 8 Swiss-border directions   every 5 min  05:30-10:30
    actuals      ENTSO-E A65/A16 actual load, CH and DE_LU, per hour (lag)         every 15 min 05:00-10:10
    ens_dyn      dynamical.org ECMWF IFS ENS, newest init (00Z of today)           every 2 min  08:00-10:45
    exaa_entsoe  ENTSO-E A44 sequence 2 (EXAA 10:15 auction) for D, AT DE_LU       every 2 min  10:15-15:00
    exaa_site    EXAA website trading results for D, FR BE NL DE AT (as collect_exaa_site) every 2 min 10:15-15:00
    ecmwf_od     ECMWF open data ENS 00Z of today (data.ecmwf.int enfo index files), steps 0 48 144 360,
                 file present or not (HEAD only)                                    every 2 min  07:20-10:45
    ec_price     Energy-Charts day-ahead price for D, CH and DE-LU                   every 2 min  11:00-13:45
    smard_price  SMARD chart_data day-ahead price for D, CH and DE-LU                every 2 min  11:00-13:45
    ec_fc        Energy-Charts public_power_forecast (day-ahead) for D, DE and CH
                 load / solar / wind_onshore / wind_offshore (DE)                    every 15 min 05:00-19:00
    prices       ENTSO-E A44 day-ahead prices for D (CH auction, SDAC), 5 zones    every 2 min  11:00-13:45
    wsfc         ENTSO-E A69/A01 wind+solar forecast for D, 5 zones                every 15 min 06:00-19:00
Every key of every due probe is checked at once (one thread each; ENTSO-E answers take 10-60 s, a serial round would
blur the times); the time logged is when that key's answer arrived. Load: at most ~27 calls at one moment, ~60 per 5 min (ENTSO-E allows 400 a minute per token). The ENTSO-E token is
shared with other jobs: on a 429 / rate-limit answer every ENTSO-E probe pauses 15 minutes.

    python release_probe.py --window morning|midday|evening|auto --until HH:MM --state STATE.json
Windows (one GitHub job each, see release_probe.yml): morning 05:00-10:10, midday 10:10-15:30, evening 15:30-19:20.
"""
import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import entsoe_api as E  # noqa: E402

UTC = timezone.utc
ZH = ZoneInfo("Europe/Zurich")
END_DAY = date(2027, 1, 10)       # last day the probe runs (Zurich)
OUT = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent)) / "data" / "release_probe"
WINDOWS = {"morning": ("05:00", "10:10"), "midday": ("10:10", "15:30"), "evening": ("15:30", "19:20")}
ZONES5 = ["CH", "DE_LU", "FR", "IT_NORTH", "AT"]
NEIGH = {"DE_LU": "DE_LU", "FR": "FR", "IT": "IT", "AT": "AT"}
DIRS = [(a, b) for n in NEIGH for a, b in (("CH", n), (n, "CH"))]
PAUSE = {"until": None}           # ENTSO-E back-off after a rate-limit answer


def hm(s):
    h, m = map(int, s.split(":"))
    return h * 60 + m


def ymdhm(t):
    return t.strftime("%Y%m%d%H%M")


def day_bounds(d):
    t0 = datetime.combine(d, datetime.min.time(), ZH).astimezone(UTC)
    return t0, datetime.combine(d + timedelta(days=1), datetime.min.time(), ZH).astimezone(UTC)


def entsoe(token, params):
    """One request with one retry (ENTSO-E answers 599 gateway timeouts now and then; a check that still fails counts
    as unknown, not as 'not seen'); a rate-limit answer pauses all ENTSO-E probes for 15 minutes."""
    now = datetime.now(UTC)
    if PAUSE["until"] and now < PAUSE["until"]:
        raise RuntimeError("paused")
    try:
        return E.fetch(token, params, tries=2)
    except Exception as ex:
        if "429" in str(ex) or "rate" in str(ex).lower():
            PAUSE["until"] = now + timedelta(minutes=15)
            print(f"  ENTSO-E rate limit at {now:%H:%M}Z: all ENTSO-E probes pause 15 min", flush=True)
        raise


def par(keys, fn):
    """{key: (seen True/False, or None when the check failed; UTC time the answer arrived)}, all keys at once (ENTSO-E
    answers take 10-60 s each, so a serial round would blur the times)."""
    from concurrent.futures import ThreadPoolExecutor

    def one(k):
        try:
            v = bool(fn(k))
        except Exception as ex:
            if str(ex) != "paused":
                print(f"    {k}: check failed ({type(ex).__name__})", flush=True)
            v = None
        return k, v, datetime.now(UTC)

    with ThreadPoolExecutor(max(1, len(keys))) as ex:
        return {k: (v, t) for k, v, t in ex.map(one, keys)}


def full_day(s, d, need=23):
    """True when the hourly series s has at least `need` hours with a value inside Zurich day d."""
    if s is None or not len(s):
        return False
    t0, t1 = day_bounds(d)
    return int(s[(s.index >= t0) & (s.index < t1)].notna().sum()) >= need


# ------------------------------------------------------------------ probes: each returns par(...) output
def p_loadfc(token, d):
    t0, t1 = day_bounds(d)
    return par(ZONES5, lambda z: full_day(E.parse_series(entsoe(token, {
        "documentType": "A65", "processType": "A01", "outBiddingZone_Domain": E.EIC[z],
        "periodStart": ymdhm(t0), "periodEnd": ymdhm(t1)})), d))


def p_ntc(token, d):
    import collect_entsoe_borders as B
    t0, t1 = day_bounds(d)

    def one(k):
        a, b = k.split(">")
        raw = entsoe(token, {"documentType": "A61", "contract_MarketAgreement.Type": "A01",
                             "in_Domain": B.eic(b, t0), "out_Domain": B.eic(a, t0),
                             "periodStart": ymdhm(t0), "periodEnd": ymdhm(t1)})
        return full_day(E.parse_series(raw, full_period=True), d)
    return par([f"{a}>{b}" for a, b in DIRS], one)


def p_wsfc(token, d):
    t0, t1 = day_bounds(d)
    return par(ZONES5, lambda z: full_day(E.parse_series(entsoe(token, {
        "documentType": "A69", "processType": "A01", "in_Domain": E.EIC[z],
        "periodStart": ymdhm(t0), "periodEnd": ymdhm(t1)})), d))


def p_actuals(token, d):
    """Per hour of the last 30 h: key '<zone> <hour UTC>' seen when the hour is complete (d is not used)."""
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    t0, t1 = now - timedelta(hours=30), now + timedelta(hours=1)
    series = {}

    def one(z):
        series[z] = E.parse_series(entsoe(token, {
            "documentType": "A65", "processType": "A16", "outBiddingZone_Domain": E.EIC[z],
            "periodStart": ymdhm(t0), "periodEnd": ymdhm(t1)}), complete_hours=True)
        return True
    got, out = par(["CH", "DE_LU"], one), {}
    for z, (ok, t) in got.items():
        if not ok:
            continue
        s = series[z]
        for h in pd.date_range(t0, now - timedelta(hours=1), freq="1h"):
            out[f"{z} {h:%Y-%m-%dT%H}Z"] = (bool(h in s.index and pd.notna(s.get(h))), t)
    return out


def _prices(token, d, zones, seq):
    import collect_entsoe_exaa as X
    t0, t1 = day_bounds(d)

    def one(z):
        p = {"documentType": "A44", "in_Domain": E.EIC[z], "out_Domain": E.EIC[z],
             "contract_MarketAgreement.type": "A01", "periodStart": ymdhm(t0), "periodEnd": ymdhm(t1)}
        if seq == 2 or z in ("DE_LU", "AT"):
            p["classificationSequence_AttributeInstanceComponent.position"] = str(seq)
        rows = X.parse_prices(entsoe(token, p))
        s = pd.Series({pd.Timestamp(t).tz_convert(UTC): v for t, _, v in rows}, dtype=float).sort_index()
        return full_day(s.resample("1h").mean() if len(s) else s, d)
    return par(zones, one)


def p_exaa_entsoe(token, d):
    return _prices(token, d, ["AT", "DE_LU"], 2)


def p_prices(token, d):
    return _prices(token, d, ZONES5, 1)


def p_exaa_site(token, d):
    import collect_exaa_site as S
    return par(["FR", "BE", "NL", "DE", "AT"], lambda z: S.fetch(d.isoformat(), z, "grey", ""))


def _get(url, head=False):
    """One GET/HEAD (30 s; Energy-Charts 60 s, its API is slow). Returns the response; a network error raises (the
    check counts as unknown, never as 'not seen')."""
    import requests
    return (requests.head if head else requests.get)(url, timeout=60 if "energy-charts" in url else 30,
                                                     headers={"User-Agent": "collector (public data)"})


ECMWF_OD = "https://data.ecmwf.int/forecasts/{t:%Y%m%d}/00z/ifs/0p25/enfo/{t:%Y%m%d}000000-{s}h-enfo-ef.index"


def p_ecmwf_od(token, d):
    """ECMWF open data ENS 00Z of today: is the index file of the step there (HEAD; 404 = not yet)? The directory
    listing's times are the schedule, not the arrival, so presence is probed."""
    t = datetime.now(UTC)

    def one(k):
        r = _get(ECMWF_OD.format(t=t, s=int(k[4:])), head=True)
        if r.status_code in (200, 404):
            return r.status_code == 200
        raise RuntimeError(f"HTTP {r.status_code}")
    return par([f"step{s}" for s in (0, 48, 144, 360)], one)


def _ec_series(j, key):
    if not isinstance(j, dict) or key not in j:
        raise RuntimeError("unexpected answer")
    idx = pd.to_datetime(j.get("unix_seconds") or [], unit="s", utc=True)
    s = pd.Series(pd.to_numeric(pd.Series(j[key] or [], dtype=object), errors="coerce").values, index=idx[:len(j[key] or [])])
    return s.resample("1h").mean() if len(s) else s


def p_ec_price(token, d):
    a, b = d.isoformat(), (d + timedelta(days=1)).isoformat()
    return par(["CH", "DE-LU"], lambda z: full_day(_ec_series(
        _get(f"https://api.energy-charts.info/price?bzn={z}&start={a}&end={b}").json(), "price"), d))


SMARD_ID = {"CH": 259, "DE-LU": 4169}     # filter ids as in collect_smard_prices.py


def p_smard_price(token, d):
    base = "https://www.smard.de/app/chart_data"

    def one(z):
        f = SMARD_ID[z]
        ts = _get(f"{base}/{f}/DE/index_quarterhour.json").json()["timestamps"][-1]
        ser = _get(f"{base}/{f}/DE/{f}_DE_quarterhour_{ts}.json").json().get("series") or []
        s = pd.Series({pd.Timestamp(t, unit="ms", tz="UTC"): v for t, v in ser if v is not None}, dtype=float)
        return full_day(s.sort_index().resample("1h").mean() if len(s) else s, d)
    return par(list(SMARD_ID), one)


EC_FC = ["de load", "de solar", "de wind_onshore", "de wind_offshore", "ch load", "ch solar"]


def p_ec_fc(token, d):
    a, b = d.isoformat(), (d + timedelta(days=1)).isoformat()

    def one(k):
        c, typ = k.split()
        j = _get(f"https://api.energy-charts.info/public_power_forecast?country={c}&production_type={typ}"
                 f"&forecast_type=day-ahead&start={a}&end={b}").json()
        return full_day(_ec_series(j, "forecast_values"), d, need=6 if typ == "solar" else 23)   # solar: night may be empty
    return par(EC_FC, one)


def p_ens_dyn(token, d):
    """dynamical.org ENS: is today's 00Z init in the archive (what the live ens_fetch reads)? Metadata only."""
    import dynamical_catalog as dc
    today0 = pd.Timestamp(datetime.now(UTC).date())
    return par(["00Z"], lambda k: pd.Timestamp(
        dc.open("ecmwf-ifs-ens-forecast-15-day-0-25-degree").init_time.values[-1]) >= today0)


# name: (every minutes, start, end, function, uses ENTSO-E)
PROBES = {
    "loadfc": (5, "05:00", "10:30", p_loadfc, True),
    "ntc": (5, "05:30", "10:30", p_ntc, True),
    "actuals": (15, "05:00", "10:10", p_actuals, True),
    "ens_dyn": (2, "08:00", "10:45", p_ens_dyn, False),
    "exaa_entsoe": (2, "10:15", "15:00", p_exaa_entsoe, True),
    "exaa_site": (2, "10:15", "15:00", p_exaa_site, False),
    "prices": (2, "11:00", "13:45", p_prices, True),
    "ecmwf_od": (2, "07:20", "10:45", p_ecmwf_od, False),
    "ec_price": (2, "11:00", "13:45", p_ec_price, False),
    "smard_price": (2, "11:00", "13:45", p_smard_price, False),
    "ec_fc": (15, "05:00", "19:00", p_ec_fc, False),
    "wsfc": (15, "06:00", "19:00", p_wsfc, True),
}


def auto_window(now_zh):
    m = now_zh.hour * 60 + now_zh.minute
    for w, (a, b) in WINDOWS.items():
        if hm(a) - 75 <= m < hm(b):
            return w
    return None


def write(new_rows):
    if not new_rows:
        return
    OUT.mkdir(parents=True, exist_ok=True)
    f = OUT / f"{datetime.now(UTC):%Y-%m}.csv"
    pd.DataFrame(new_rows).to_csv(f, mode="a", header=not f.exists(), index=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--window", default="auto")
    ap.add_argument("--until", help="stop at this Zurich time (default: window end)")
    ap.add_argument("--state", required=True)
    a = ap.parse_args()
    now_zh = datetime.now(ZH)
    if now_zh.date() > END_DAY:
        print(f"release probe ended {END_DAY} (nothing to do)"); return 0
    w = auto_window(now_zh) if a.window == "auto" else a.window
    if not w:
        print(f"{now_zh:%H:%M} Zurich: outside every window"); return 0
    w0, w1 = WINDOWS[w]
    stop = min(hm(w1), hm(a.until)) if a.until else hm(w1)
    token = os.environ.get("ENTSOE_TOKEN", "").strip()
    st = json.loads(Path(a.state).read_text()) if Path(a.state).exists() else {}
    if st.get("day") != now_zh.date().isoformat():
        st = {"day": now_zh.date().isoformat(), "seen": [], "last_no": {}, "n": {}, "next": {}}
    # keys already logged today (an earlier window or chunk) are not probed again
    f = OUT / f"{datetime.now(UTC):%Y-%m}.csv"
    if f.exists():
        prev = pd.read_csv(f, dtype=str)
        st["seen"] = sorted(set(st["seen"]) | {f"{r.probe}|{r.key}|{r.target}" for r in prev.itertuples()})
    seen = set(st["seen"])
    d = now_zh.date() + timedelta(days=1)
    total_new = 0
    print(f"window {w} {w0}-{w1} Zurich, this call until {stop // 60:02d}:{stop % 60:02d}", flush=True)
    while True:
        nz = datetime.now(ZH)
        m = nz.hour * 60 + nz.minute
        if m >= stop:
            break
        due = []
        for name, (every, s0, s1, fn, uses_entsoe) in PROBES.items():
            lo, hi = max(hm(s0), hm(w0)), min(hm(s1), hm(w1))
            if not (lo <= m < hi) or (uses_entsoe and not token):
                continue
            nxt = st["next"].get(name)
            if nxt and datetime.now(UTC) < datetime.fromisoformat(nxt):
                continue
            due.append((name, every, fn))
        rows = []
        from concurrent.futures import ThreadPoolExecutor

        def run(item):
            name, every, fn = item
            t = datetime.now(UTC)
            st["next"][name] = (t.replace(second=0, microsecond=0) + timedelta(minutes=every)).isoformat()
            try:
                return name, fn(token, d)
            except Exception as ex:
                if str(ex) != "paused":
                    print(f"  {name}: check failed ({type(ex).__name__})", flush=True)
                return name, {}
        with ThreadPoolExecutor(max(1, len(due))) as ex:
            results = list(ex.map(run, due))
        for name, res in results:
            # ens_dyn: the init day (UTC) of the run looked for, so every day gets its own row
            target = "hour" if name == "actuals" else (
                f"{datetime.now(UTC):%Y-%m-%d}" if name in ("ens_dyn", "ecmwf_od") else d.isoformat())
            for key, (ok, t) in res.items():
                k = f"{name}|{key}|{target}"
                if k in seen or ok is None:
                    continue
                ts = t.strftime("%Y-%m-%dT%H:%M:%SZ")
                if ok and name == "actuals" and k not in st["last_no"]:
                    seen.add(k)          # hour already there at the first look: tells nothing about the lag
                    continue
                if ok:
                    rows.append({"probe": name, "key": key, "target": target, "first_seen_utc": ts,
                                 "last_not_seen_utc": st["last_no"].get(k, ""), "checks_before": st["n"].get(k, 0)})
                    seen.add(k)
                else:
                    st["last_no"][k] = ts
                    st["n"][k] = st["n"].get(k, 0) + 1
        if rows:
            write(rows)
            total_new += len(rows)
            print(f"  {datetime.now(ZH):%H:%M} Zurich: {len(rows)} first sightings "
                  f"({', '.join(sorted({r['probe'] for r in rows}))})", flush=True)
        st["seen"] = sorted(seen)
        Path(a.state).write_text(json.dumps(st))
        time.sleep(max(5, 60 - datetime.now(UTC).second))
    print(f"window {w}: {total_new} first sightings in this call", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
