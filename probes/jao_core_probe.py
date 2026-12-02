"""JAO Core day-ahead flow-based probe (Multizone chat, 2 Dec 2026), part 3: presolved filter, Swiss elements,
size per day, publication time (lastModifiedOn) of recent delivery days. Prints counts, sizes, field names and
timestamps only (public logs), never values."""
import gzip, io, json
from datetime import date, datetime, timedelta, timezone
import requests

BASE = "https://publicationtool.jao.eu/core/api/data/"
S = requests.Session(); S.headers["User-Agent"] = "collector-public probe"


def win(d, hours=24, start_h=0):
    t0 = datetime(d.year, d.month, d.day, tzinfo=timezone.utc) - timedelta(hours=1) + timedelta(hours=start_h)
    return {"FromUtc": t0.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "ToUtc": (t0 + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S.000Z")}


def gz(rows):
    b = io.BytesIO()
    with gzip.GzipFile(fileobj=b, mode="wb") as f:
        f.write(json.dumps(rows).encode())
    return len(b.getvalue())


def get(ep, p):
    r = S.get(BASE + ep, params=p, timeout=300)
    if r.status_code != 200:
        return None, f"HTTP {r.status_code} {r.text[:200]!r}"
    return r.json(), None


print("now UTC", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"))
d = date(2026, 12, 1)
# presolved filter variants, one hour
for flt in ['{"Presolved":true}', '{"presolved":true}']:
    j, err = get("finalComputation", {**win(d, 1), "Skip": 0, "Take": 100000, "Filter": flt})
    if err:
        print(f"filter {flt}: {err}"); continue
    rows = j["data"]
    pre = sum(1 for x in rows if x.get("presolved"))
    print(f"filter {flt}: {len(rows)} rows (withFilter {j.get('totalRowsWithFilter')}, total {j.get('totalRows')}), "
          f"presolved among them {pre}, applied {str(j.get('appliedFilter'))[:120]}")
# full hour: tso counts, Swiss elements, sizes
j, err = get("finalComputation", {**win(d, 1), "Skip": 0, "Take": 100000})
if err:
    print("full hour:", err)
else:
    rows = j["data"]
    from collections import Counter
    c = Counter(str(x.get("tso")) for x in rows)
    cp = Counter(str(x.get("tso")) for x in rows if x.get("presolved"))
    pre = [x for x in rows if x.get("presolved")]
    nzch = sum(1 for x in rows if x.get("ptdf_CH") not in (None, 0, 0.0))
    print(f"full hour: {len(rows)} CNEC rows, gz {gz(rows)/1e6:.2f} MB; presolved {len(pre)} rows, gz {gz(pre)/1e6:.3f} MB")
    print(f"  rows by tso: {dict(c)}")
    print(f"  presolved by tso: {dict(cp)}")
    print(f"  rows with a non-zero ptdf_CH: {nzch}; presolved with non-zero ptdf_CH: {sum(1 for x in pre if x.get('ptdf_CH') not in (None, 0, 0.0))}")
    print(f"  cneStatus values: {sorted({str(x.get('cneStatus')) for x in rows})[:10]}")
# publication time of recent delivery days
for dd in [date.today() - timedelta(days=1), date.today(), date.today() + timedelta(days=1), date.today() + timedelta(days=2)]:
    out = []
    for ep, extra in [("maxNetPos", {}), ("finalComputation", {"Skip": 0, "Take": 1}), ("initialComputation", {"Skip": 0, "Take": 1}),
                      ("shadowPrices", {"Skip": 0, "Take": 1}), ("netPos", {})]:
        j, err = get(ep, {**win(dd, 1, 12), **extra})
        out.append(f"{ep}={'ERR' if err else (str(j.get('lastModifiedOn')) + ' n=' + str(len(j.get('data', []))))}")
    print(f"delivery {dd}: " + "; ".join(out))
# day sizes: presolved-only via paging (if filter fails) for one day
tot_pre, tot_all, tot_gz = 0, 0, 0
for h in range(24):
    j, err = get("finalComputation", {**win(d, 1, h), "Skip": 0, "Take": 100000})
    if err:
        print("hour", h, err); break
    pre = [x for x in j["data"] if x.get("presolved")]
    tot_all += len(j["data"]); tot_pre += len(pre); tot_gz += gz(pre)
print(f"day {d}: {tot_all} CNEC rows, {tot_pre} presolved, presolved gz ~{tot_gz/1e6:.2f} MB/day (per-hour gz summed)")
j, err = get("shadowPrices", {**win(d), "Skip": 0, "Take": 100000})
print("shadowPrices day:", err or f"{len(j['data'])} rows, gz {gz(j['data'])/1e6:.3f} MB")
