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
actual, actual_status, fetched_utc). Benchmark for our CH FCR forecast; preview history from 25 Nov 2026."""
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


def main() -> int:
    if "--product" in sys.argv and sys.argv[sys.argv.index("--product") + 1] == "fcr-ch":
        return fcr_ch()
    rows, days, before = [], [], None
    for _ in range(16):                                  # up to 14 days of history + slack
        p = get("/preview", variant="15m", **({"beforeDay": before} if before else {}))["preview"]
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
    n = upsert(OUT / "telescope_ch_15m.csv", pd.DataFrame(rows), ["valid_utc"]) if rows else 0
    print(f"preview: {len(rows)} quarter-hours, days {min(days) if days else '-'} .. {max(days) if days else '-'} "
          f"({len(days)} days); file rows {n}")
    today = pd.Timestamp.now(tz="Europe/Zurich").normalize()
    want = [(today - pd.Timedelta(days=k)).strftime("%Y-%m-%d") for k in range(15, -1, -1)]
    mrows = []
    for d in want:
        try:
            js = get("/performance/delivery-days", variant="15m", period="date", day=d)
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
    m = upsert(OUT / "telescope_ch_mae.csv", pd.DataFrame(mrows), ["delivery_day", "decision_time", "horizon_days"]) \
        if mrows else 0
    print(f"performance: {len(mrows)} rows for {len(want)} delivery days; file rows {m}")
    return 0 if rows and mrows else 1


if __name__ == "__main__":
    sys.exit(main())
