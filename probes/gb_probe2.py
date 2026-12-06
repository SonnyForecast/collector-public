"""GB inputs probe, part 2 (6 Dec 2026): coverage of the day-ahead demand forecast for D+1, the NESO embedded
solar/wind archive, LCCC IMRP actuals, and Nord Pool publication times. Counts, ranges and timestamps only."""
import csv, io
import requests

S = requests.Session(); S.headers["User-Agent"] = "collector-probe"
B = "https://data.elexon.co.uk/bmrs/api/v1"


def j(url, **p):
    try:
        r = S.get(url, params=p, timeout=90)
        print("  status", r.status_code, "bytes", len(r.content))
        return r.json() if r.ok else None
    except Exception as e:  # noqa: BLE001
        print("  ERROR", type(e).__name__, str(e)[:100]); return None


for day in ("2022-01-05", "2024-06-05", "2026-12-05"):
    for ds in ("NDF", "TSDF", "NDFD", "WINDFOR"):
        print("==", ds, day, "publishes 05:00-10:00 UTC")
        d = j(f"{B}/datasets/{ds}/stream", publishDateTimeFrom=f"{day}T05:00Z", publishDateTimeTo=f"{day}T10:00Z")
        if d:
            rows = d if isinstance(d, list) else d.get("data", [])
            by = {}
            for x in rows:
                by.setdefault(x["publishTime"], []).append(str(x.get("startTime") or x.get("forecastDate")))
            for pt in sorted(by)[:: max(1, len(by) // 4)] + sorted(by)[-1:]:
                print("   ", pt, "n", len(by[pt]), "target", min(by[pt]), "to", max(by[pt]))

print("== NESO embedded solar & wind package resources")
d = j("https://api.neso.energy/api/3/action/package_show", id="embedded-wind-and-solar-forecasts")
if d:
    for x in d["result"]["resources"]:
        print("   ", (x.get("name") or "")[:60], "|", x.get("format"), "|", (x.get("url") or "")[-60:])
for pkg in ("day-ahead-wind-forecast", "1-day-ahead-demand-forecast"):
    print("==", pkg)
    d = j("https://api.neso.energy/api/3/action/package_show", id=pkg)
    if d:
        for x in d["result"]["resources"]:
            print("   ", (x.get("name") or "")[:60], "|", x.get("format"), "| datastore", x.get("datastore_active"), "|", x.get("id"))

print("== LCCC IMRP actuals")
d = j("https://dp.lowcarboncontracts.uk/api/3/action/package_show", id="imrp-actuals")
if d:
    for x in d["result"]["resources"]:
        print("   ", x.get("name"), x.get("format"), (x.get("url") or "")[-70:], x.get("last_modified"))
        if x.get("format", "").upper() == "CSV" and "Definitions" not in (x.get("name") or ""):
            r = S.get(x["url"], timeout=120)
            print("    csv status", r.status_code, "bytes", len(r.content))
            rows = list(csv.reader(io.StringIO(r.text)))
            print("    header", rows[0][:8], "rows", len(rows) - 1)
            print("    first", rows[1][:2], "last", rows[-1][:2])

print("== Nord Pool UK updatedAt, last 10 delivery days")
import datetime as dt
for k in range(10):
    day = (dt.date(2026, 12, 6) - dt.timedelta(days=k)).isoformat()
    try:
        r = S.get("https://dataportal-api.nordpoolgroup.com/api/DayAheadPrices", timeout=60,
                  params={"date": day, "market": "N2EX_DayAhead", "deliveryArea": "UK", "currency": "GBP"})
        jj = r.json() if r.ok and r.text.strip() else {}
        print("   ", day, r.status_code, "rows", len(jj.get("multiAreaEntries", [])), "updatedAt", jj.get("updatedAt"), "version", jj.get("version"))
    except Exception as e:  # noqa: BLE001
        print("   ", day, "ERROR", type(e).__name__)
print("done")
