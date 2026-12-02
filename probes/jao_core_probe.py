"""JAO Core day-ahead flow-based probe (Multizone chat, 2 Dec 2026). Which publication-tool endpoints answer, how big
a day is (raw and as a compact summary), and whether D+1 is already published at run time. Prints counts, sizes
and field names only (public logs), never values."""
import gzip, io, json, sys, time
from datetime import date, datetime, timedelta, timezone
import requests

BASE = "https://publicationtool.jao.eu/core/api/data/"
EPS = ["maxNetPos", "maxExchanges", "finalComputation", "initialComputation", "shadowPrices", "netPos",
       "refprog", "validationReductions", "lta", "allocationConstraint", "priceSpread", "congestionIncome"]
S = requests.Session(); S.headers["User-Agent"] = "collector-public probe"


def fetch(ep, d):
    t0 = datetime(d.year, d.month, d.day, tzinfo=timezone.utc) - timedelta(hours=1)  # CET delivery day
    t1 = t0 + timedelta(days=1)
    p = {"FromUtc": t0.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "ToUtc": t1.strftime("%Y-%m-%dT%H:%M:%S.000Z")}
    tic = time.time()
    r = S.get(BASE + ep, params=p, timeout=180)
    return r, time.time() - tic


def gz_size(rows):
    b = io.BytesIO()
    with gzip.GzipFile(fileobj=b, mode="wb") as f:
        f.write(json.dumps(rows).encode())
    return len(b.getvalue())


now = datetime.now(timezone.utc)
print("now UTC", now.strftime("%Y-%m-%d %H:%M"))
days = [date(2022, 6, 15), date(2024, 1, 15), date(2026, 3, 20), date.today(), date.today() + timedelta(days=1)]
for d in days:
    print(f"== delivery {d}")
    for ep in EPS:
        try:
            r, dt = fetch(ep, d)
        except Exception as e:
            print(f"  {ep}: error {type(e).__name__}"); continue
        if r.status_code != 200:
            print(f"  {ep}: HTTP {r.status_code} ({dt:.0f}s)"); continue
        try:
            j = r.json()
        except Exception:
            print(f"  {ep}: not json, {len(r.content)} B"); continue
        rows = j.get("data", j) if isinstance(j, dict) else j
        n = len(rows) if isinstance(rows, list) else -1
        keys = sorted(rows[0].keys()) if n > 0 and isinstance(rows[0], dict) else []
        ts = sorted({x.get("dateTimeUtc") for x in rows if isinstance(x, dict)}) if n > 0 else []
        msg = f"  {ep}: {n} rows, {len(r.content)/1e6:.2f} MB raw, gz {gz_size(rows)/1e6:.2f} MB, {len(ts)} MTUs, {dt:.0f}s"
        if ep == "finalComputation" and n > 0:
            pre = [x for x in rows if x.get("presolved")]
            msg += f"; presolved {len(pre)} rows, gz {gz_size(pre)/1e6:.3f} MB"
            tsos = sorted({str(x.get("tso")) for x in rows})
            ch = [x for x in rows if str(x.get("tso", "")).upper() in ("SWISSGRID", "CH")]
            msg += f"; tso names {tsos[:20]}; CH-tagged rows {len(ch)}"
        print(msg)
        if keys:
            print(f"    fields: {keys[:60]}")
