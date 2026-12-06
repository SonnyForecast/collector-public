"""GB inputs probe, part 3 (6 Dec 2026): field names, sizes and publication times of the NESO day-ahead demand and
embedded solar archives, LCCC IMRP JSON dump, and when Elexon NDF first covers all of the next day. No values."""
import csv, io
import requests

S = requests.Session(); S.headers["User-Agent"] = "Mozilla/5.0 (collector-probe)"
N = "https://api.neso.energy/api/3/action"


def head_csv(name, url, n=3):
    try:
        r = S.get(url, timeout=180, stream=True)
        print("==", name, "status", r.status_code, "len", r.headers.get("content-length"))
        if not r.ok:
            return
        lines = []
        for ln in r.iter_lines(decode_unicode=True):
            lines.append(ln)
            if len(lines) > n:
                break
        rd = list(csv.reader(lines))
        print("  header", rd[0])
        if len(rd) > 1:
            # print only timestamp-like columns of the first row
            print("  first row time cols", [v for k, v in zip(rd[0], rd[1]) if any(t in k.lower() for t in ("date", "time", "period", "target"))])
    except Exception as e:  # noqa: BLE001
        print("  ERROR", type(e).__name__, str(e)[:100])


for pkg, want in (("1-day-ahead-demand-forecast", "Historic"), ("embedded-wind-and-solar-forecasts", "Archive 2024"),
                  ("embedded-wind-and-solar-forecasts", "Archive 2026"), ("day-ahead-wind-forecast", "Historic Day Ahead Wind Forecasts")):
    r = S.get(f"{N}/package_show", params={"id": pkg}, timeout=60).json()
    for x in r["result"]["resources"]:
        if want in (x.get("name") or ""):
            head_csv(f"{pkg} / {x['name']}", x["url"])
            if x.get("datastore_active"):
                q = S.get(f"{N}/datastore_search", params={"resource_id": x["id"], "limit": 1}, timeout=60).json()
                print("  datastore total rows", q["result"].get("total"))
            break

# NESO historic DA demand: how many forecast issues per target day (SQL)
r = S.get(f"{N}/package_show", params={"id": "1-day-ahead-demand-forecast"}, timeout=60).json()
rid = [x["id"] for x in r["result"]["resources"] if "Historic" in x["name"]][0]
q = S.get(f"{N}/datastore_search", params={"resource_id": rid, "limit": 3, "sort": "_id desc"}, timeout=60).json()
print("== NESO historic DA demand last rows time cols", [{k: v for k, v in row.items() if any(t in k.lower() for t in ("date", "time", "period"))} for row in q["result"]["records"]])
q = S.get(f"{N}/datastore_search", params={"resource_id": rid, "limit": 3, "sort": "_id asc"}, timeout=60).json()
print("   first rows time cols", [{k: v for k, v in row.items() if any(t in k.lower() for t in ("date", "time", "period"))} for row in q["result"]["records"]])

# LCCC IMRP JSON datastore
for u in ("https://dp.lowcarboncontracts.uk/api/3/action/datastore_search?resource_id=d0e58993-d8b2-4ab5-90e0-518b1e7b2f1e&limit=2",
          "https://dp.lowcarboncontracts.uk/api/3/action/datastore_search?resource_id=d0e58993-d8b2-4ab5-90e0-518b1e7b2f1e&limit=2&sort=_id%20desc"):
    try:
        r = S.get(u, timeout=60); print("== LCCC IMRP datastore", r.status_code)
        if r.ok:
            res = r.json()["result"]; print("  total", res.get("total"), "fields", [f["id"] for f in res["fields"]])
            print("  time cols", [{k: v for k, v in row.items() if any(t in k.lower() for t in ("date", "time", "period", "hour"))} for row in res["records"]])
    except Exception as e:  # noqa: BLE001
        print("  ERROR", type(e).__name__)

# Elexon NDF: when does a publish first cover all of the next day? publishes 09:00-18:00 UTC on D-1
r = S.get("https://data.elexon.co.uk/bmrs/api/v1/datasets/NDF/stream", timeout=90,
          params={"publishDateTimeFrom": "2026-12-04T09:00Z", "publishDateTimeTo": "2026-12-04T18:00Z"}).json()
by = {}
for x in r:
    by.setdefault(x["publishTime"], []).append(x["startTime"])
print("== NDF publishes 4 Dec 09-18 UTC")
for pt in sorted(by):
    print("  ", pt, "n", len(by[pt]), "to", max(by[pt]))
for path, p in (("/forecast/demand/daily", {}), ("/forecast/demand/day-ahead/latest", {}),
                ("/datasets/NDFD/stream", {"publishDateTimeFrom": "2026-12-04T00:00Z", "publishDateTimeTo": "2026-12-05T00:00Z"})):
    try:
        r = S.get("https://data.elexon.co.uk/bmrs/api/v1" + path, params=p, timeout=60)
        jj = r.json(); rows = jj if isinstance(jj, list) else jj.get("data", [])
        print("==", path, r.status_code, "rows", len(rows), "fields", list(rows[0]) if rows else None)
        if rows:
            print("   publish", sorted({x.get("publishTime") for x in rows})[-2:], "targets", min(str(x.get("startTime") or x.get("forecastDate")) for x in rows), max(str(x.get("startTime") or x.get("forecastDate")) for x in rows))
    except Exception as e:  # noqa: BLE001
        print("  ERROR", path, type(e).__name__)
print("done")
