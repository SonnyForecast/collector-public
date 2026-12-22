"""Telescope Energy public CH day-ahead forecasts (benchmark for the CH runs 09:00 / 10:00 / 10:55; user, 5 Dec 2026).

Public API, no key, documented for public integrations (https://telescope.energy/docs/en/api-reference/public):
  preview   /api/v2/public/products/day-ahead-price-ch/preview?variant=15m[&beforeDay=D+1]
            one local delivery day: the last publication before the 11:00 gate (decision time 10:55), P10 / P50 / P90
            per quarter-hour + actuals (Energy-Charts); served only after delivery, history 14 days -> collected daily.
  perf      /api/v2/public/products/day-ahead-price-ch/performance/delivery-days?variant=15m&period=date&day=D
            QH MAE of P50 per decision time (09:00 / 10:00 / 10:55) and horizon for one delivery day.
Output (DATA_ROOT = HPFC-data checkout):
  data/competitor/telescope_ch_15m.csv   valid_utc, delivery_day, p10, p50, p90, actual, actual_status, fetched_utc
  data/competitor/telescope_ch_mae.csv   delivery_day, decision_time, horizon_days, mae, count, expected, provisional,
                                         computed_at, fetched_utc
Upserts (newest fetch wins; preview values are final, actuals may be provisional at first). Logs counts and days only.

--product fcr-ch (added 9 Dec 2026, thread "Build CH balancing and fundamentals forecasts"): Telescope's CH FCR
capacity-price forecast (preview product, 6 x 4 h blocks, EUR/MW/h, issued before the 08:00 D-1 gate; actuals
regelleistung.net) -> data/competitor/telescope_fcr_ch.csv (valid_utc = block start, delivery_day, p10, p50, p90,
actual, actual_status, fetched_utc). Benchmark for our CH FCR forecast; preview history from 25 Nov 2026.

--product price --zone de-lu|at|fr (added 20 Dec 2026, thread "Compare our weather forecasts with Telescope's", user:
benchmarking): same preview + performance pull as CH for day-ahead-price-<zone> (no variant; gate 12:00 CET, decision
time 11:55) -> data/competitor/telescope_<zone>_15m.csv and telescope_<zone>_mae.csv (zone with "_", same columns).
Since 20 Dec 2026 (thread "Collect Telescope forecasts for more zones", user yes) also nl, be, cz, dk1, dk2.
MAE history: the daily pull covers the last 16 delivery days. When a zone's _mae.csv does not exist yet, the pull
starts at the API's historyFrom (performance history, ~3 months; the 15-min preview keeps only 14 days), so a new zone
is backfilled on its first run. PERF_FROM=YYYY-MM-DD (or "history") forces that start for existing files too.

--product mw (added 20 Dec 2026, same thread): Telescope's DE/AT fundamentals forecasts (rolling, 15-min, MW) at the
public lead times 60 and 1440 min (forecast issued 1 h / 24 h before each quarter-hour), last MW_DAYS (default 5) days
of the 14-day public history per call -> data/competitor/telescope_mw/<slug>_<year>.csv (valid_utc, lead_min, p10,
p50, p90, actual, actual_status, fetched_utc), key valid_utc + lead_min. MW_DAYS=14 on a manual run backfills."""
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

BASE = "https://telescope.energy/api/v2/public/products/day-ahead-price-ch"
UA = {"User-Agent": "Mozilla/5.0 (benchmark collector; contact via GitHub SonnyForecast)"}
OUT = Path(os.environ.get("DATA_ROOT", ".")) / "data" / "competitor"
NOW = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get(path, **params):
    for k in range(4):
        try:
            r = requests.get(BASE + path, params=params, headers=UA, timeout=60)
        except requests.ConnectionError:            # 10 Dec 2026: "connection reset by peer" from the runner
            time.sleep(20 * (k + 1)); continue
        if r.status_code == 429:
            time.sleep(int(r.headers.get("Retry-After", "10")) + 1); continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError(f"{path}: rate limited or connection failed 4 times")


def upsert(f: Path, new: pd.DataFrame, keys: list[str]):
    if f.exists():
        old = pd.read_csv(f, dtype=str)
        new = pd.concat([old, new.astype(str)]).drop_duplicates(keys, keep="last")
    new = new.sort_values(keys)
    f.parent.mkdir(parents=True, exist_ok=True)
    new.to_csv(f, index=False)
    return len(new)


def fcr_ch() -> int:
    global BASE
    BASE = "https://telescope.energy/api/v2/public/products/fcr-ch"
    rows, days, before = [], [], None
    for _ in range(16):
        p = get("/preview", **({"beforeDay": before} if before else {}))["preview"]
        day = pd.Timestamp(p["from"]).tz_convert("Europe/Zurich").strftime("%Y-%m-%d")
        vals = [v for v in p.get("values", []) if v.get("value") is not None]
        if vals:
            days.append(day)
            for v in vals:
                rows.append({"valid_utc": pd.Timestamp(v["validTime"]).strftime("%Y-%m-%dT%H:%M:%SZ"),
                             "delivery_day": day, "p10": v.get("p10"), "p50": v.get("value"), "p90": v.get("p90"),
                             "actual": v.get("actual"), "actual_status": p.get("actualStatus"), "fetched_utc": NOW})
        before = p.get("nextBeforeDay")
        if not before:
            break
        time.sleep(1)
    n = upsert(OUT / "telescope_fcr_ch.csv", pd.DataFrame(rows), ["valid_utc"]) if rows else 0
    print(f"fcr-ch preview: {len(rows)} blocks, days {min(days) if days else '-'} .. {max(days) if days else '-'} "
          f"({len(days)} days); file rows {n}")
    return 0 if rows else 1


MW_SLUGS = ["wind-generation-de", "solar-generation-de", "total-load-de", "residual-load-de", "total-renewables-de",
            "wind-generation-at", "solar-generation-at", "total-load-at"]
MW_LEADS = [60, 1440]


def mw() -> int:
    global BASE
    ndays = int(os.environ.get("MW_DAYS", "5"))
    bad = 0
    for slug in MW_SLUGS:
        BASE = f"https://telescope.energy/api/v2/public/products/{slug}"
        rows, days = [], set()
        for lead in MW_LEADS:
            before = None
            for _ in range(ndays):
                try:
                    p = get("/preview", leadMinutes=lead, **({"beforeDay": before} if before else {}))["preview"]
                except requests.HTTPError:
                    break                                # beforeDay past the public history
                for v in p.get("values", []):
                    if v.get("value") is None:
                        continue
                    rows.append({"valid_utc": pd.Timestamp(v["validTime"]).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                 "lead_min": lead, "p10": v.get("p10"), "p50": v.get("value"), "p90": v.get("p90"),
                                 "actual": v.get("actual"), "actual_status": p.get("actualStatus"), "fetched_utc": NOW})
                    days.add(pd.Timestamp(v["validTime"]).tz_convert("Europe/Berlin").strftime("%Y-%m-%d"))
                before = p.get("nextBeforeDay")
                if not before:
                    break
                time.sleep(1)
        if not rows:
            print(f"mw {slug}: no rows"); bad += 1; continue
        df = pd.DataFrame(rows)
        n = 0
        for year, part in df.groupby(df.valid_utc.str[:4]):
            n += upsert(OUT / "telescope_mw" / f"{slug}_{year}.csv", part, ["valid_utc", "lead_min"])
        print(f"mw {slug}: {len(rows)} rows, days {min(days)} .. {max(days)} ({len(days)} days); file rows {n}")
    return 1 if bad else 0


def main() -> int:
    prod = sys.argv[sys.argv.index("--product") + 1] if "--product" in sys.argv else "ch"
    if prod == "fcr-ch":
        return fcr_ch()
    if prod == "mw":
        return mw()
    global BASE
    variant, tag = {"variant": "15m"}, "ch"
    if prod == "price":
        zone = sys.argv[sys.argv.index("--zone") + 1]
        BASE = f"https://telescope.energy/api/v2/public/products/day-ahead-price-{zone}"
        variant, tag = {}, zone.replace("-", "_")
    rows, days, before = [], [], None
    for _ in range(16):                                  # up to 14 days of history + slack
        p = get("/preview", **variant, **({"beforeDay": before} if before else {}))["preview"]
        day = pd.Timestamp(p["from"]).tz_convert("Europe/Zurich").strftime("%Y-%m-%d")
        vals = [v for v in p.get("values", []) if v.get("value") is not None]
        if vals:
            days.append(day)
            for v in vals:
                rows.append({"valid_utc": pd.Timestamp(v["validTime"]).strftime("%Y-%m-%dT%H:%M:%SZ"),
                             "delivery_day": day, "p10": v.get("p10"), "p50": v.get("value"), "p90": v.get("p90"),
                             "actual": v.get("actual"), "actual_status": p.get("actualStatus"), "fetched_utc": NOW})
        before = p.get("nextBeforeDay")
        if not before:
            break
        time.sleep(1)
    n = upsert(OUT / f"telescope_{tag}_15m.csv", pd.DataFrame(rows), ["valid_utc"]) if rows else 0
    print(f"preview: {len(rows)} quarter-hours, days {min(days) if days else '-'} .. {max(days) if days else '-'} "
          f"({len(days)} days); file rows {n}")
    today = pd.Timestamp.now(tz="Europe/Zurich").normalize()
    start = today - pd.Timedelta(days=15)
    mae_file = OUT / f"telescope_{tag}_mae.csv"
    pf = os.environ.get("PERF_FROM", "").strip() or ("history" if not mae_file.exists() else "")
    if pf == "history":
        js = get("/performance/delivery-days", **variant, period="date", day=today.strftime("%Y-%m-%d"))
        hf = js.get("performance", js).get("historyFrom")
        if hf:
            start = min(start, pd.Timestamp(hf, tz="Europe/Zurich"))
    elif pf:
        start = min(start, pd.Timestamp(pf, tz="Europe/Zurich"))
    want = [d.strftime("%Y-%m-%d") for d in pd.date_range(start, today, freq="D")]
    mrows = []
    for d in want:
        try:
            js = get("/performance/delivery-days", **variant, period="date", day=d)
        except requests.HTTPError:
            continue
        perf = js.get("performance", js)
        for pt in perf.get("points", []):
            if pt.get("value") is None:
                continue
            mrows.append({"delivery_day": d, "decision_time": pt.get("decisionTime"), "horizon_days": pt.get("horizonDays"),
                          "mae": pt.get("value"), "count": pt.get("count"), "expected": pt.get("expected"),
                          "provisional": pt.get("provisional"), "computed_at": perf.get("computedAt"), "fetched_utc": NOW})
        time.sleep(0.5)
    m = upsert(mae_file, pd.DataFrame(mrows), ["delivery_day", "decision_time", "horizon_days"]) \
        if mrows else 0
    print(f"performance: {len(mrows)} rows for {len(want)} delivery days; file rows {m}")
    return 0 if rows and mrows else 1


if __name__ == "__main__":
    sys.exit(main())
