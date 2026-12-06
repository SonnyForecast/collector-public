"""GB inputs probe (6 Dec 2026): which free sources give GB day-ahead prices, EUR/GBP rates and GB wind / solar /
demand forecasts with publication times, and how far back. Prints counts, date ranges, field names and publication
timestamps only, never values."""
import json
import requests

S = requests.Session()
S.headers["User-Agent"] = "collector-probe"


def get(url, **kw):
    try:
        r = S.get(url, timeout=60, **kw)
        return r
    except Exception as e:  # noqa: BLE001
        print("  ERROR", type(e).__name__, str(e)[:120])
        return None


def show(name, url, **kw):
    print("==", name)
    r = get(url, **kw)
    if r is None:
        return None
    print("  status", r.status_code, "bytes", len(r.content), "type", r.headers.get("content-type", "")[:40])
    return r if r.ok else None


# 1. ECB EUR/GBP daily reference rate
r = show("ECB EUR/GBP daily", "https://data-api.ecb.europa.eu/service/data/EXR/D.GBP.EUR.SP00.A",
         params={"startPeriod": "2015-01-01", "format": "csvdata"})
if r is not None:
    lines = r.text.strip().splitlines()
    h = lines[0].split(",")
    i = h.index("TIME_PERIOD")
    print("  rows", len(lines) - 1, "from", lines[1].split(",")[i], "to", lines[-1].split(",")[i])

# 2. LCCC data portal (CKAN): IMRP = GB hourly day-ahead reference price
r = show("LCCC CKAN search imrp", "https://dp.lowcarboncontracts.uk/api/3/action/package_search", params={"q": "IMRP"})
if r is not None:
    for p in r.json()["result"]["results"][:5]:
        print("  pkg", p["name"], "|", [(x.get("name") or "")[:40] + " " + (x.get("format") or "") for x in p["resources"]][:4])

# 3. Nord Pool public data portal: N2EX day-ahead (UK), GBP
for day in ("2026-12-05", "2024-01-10", "2022-01-10"):
    r = show(f"Nord Pool N2EX day-ahead UK {day}", "https://dataportal-api.nordpoolgroup.com/api/DayAheadPrices",
             params={"date": day, "market": "N2EX_DayAhead", "deliveryArea": "UK", "currency": "GBP"})
    if r is not None and r.text.strip():
        j = r.json()
        print("  keys", list(j)[:12])
        print("  rows", len(j.get("multiAreaEntries", [])), "updatedAt", j.get("updatedAt"),
              "first", (j.get("multiAreaEntries") or [{}])[0].get("deliveryStart"))
r = show("Nord Pool N2EX day-ahead UK EUR 2026-12-05", "https://dataportal-api.nordpoolgroup.com/api/DayAheadPrices",
         params={"date": "2026-12-05", "market": "N2EX_DayAhead", "deliveryArea": "UK", "currency": "EUR"})
if r is not None and r.text.strip():
    j = r.json(); print("  rows", len(j.get("multiAreaEntries", [])), "updatedAt", j.get("updatedAt"),
                        "exchangeRate key", [k for k in j if "rate" in k.lower() or "exchange" in k.lower()])

# 4. Elexon Insights: wind forecast (WINDFOR) and day-ahead demand forecast, with publish times
B = "https://data.elexon.co.uk/bmrs/api/v1"
for name, url, params in [
    ("WINDFOR stream 2022-01-05", f"{B}/datasets/WINDFOR/stream",
     {"publishDateTimeFrom": "2022-01-05T00:00Z", "publishDateTimeTo": "2022-01-05T08:00Z"}),
    ("WINDFOR stream 2026-12-05", f"{B}/datasets/WINDFOR/stream",
     {"publishDateTimeFrom": "2026-12-05T00:00Z", "publishDateTimeTo": "2026-12-05T08:00Z"}),
    ("NDF stream 2022-01-05", f"{B}/datasets/NDF/stream",
     {"publishDateTimeFrom": "2022-01-05T00:00Z", "publishDateTimeTo": "2022-01-05T08:00Z"}),
    ("NDF stream 2026-12-05", f"{B}/datasets/NDF/stream",
     {"publishDateTimeFrom": "2026-12-05T00:00Z", "publishDateTimeTo": "2026-12-05T08:00Z"}),
    ("demand day-ahead history 2022-01-05", f"{B}/forecast/demand/day-ahead/history",
     {"publishTime": "2022-01-05T07:30Z"}),
    ("DGWS (day-ahead wind+solar gen) 2022-01-05", f"{B}/datasets/DGWS/stream",
     {"publishDateTimeFrom": "2022-01-05T00:00Z", "publishDateTimeTo": "2022-01-05T08:00Z"}),
    ("DGWS 2026-12-05", f"{B}/datasets/DGWS/stream",
     {"publishDateTimeFrom": "2026-12-05T00:00Z", "publishDateTimeTo": "2026-12-05T08:00Z"}),
    ("MID 2026-12-05", f"{B}/datasets/MID/stream", {"from": "2026-12-05T00:00Z", "to": "2026-12-05T06:00Z"}),
]:
    r = show(name, url, params=params)
    if r is not None:
        j = r.json()
        rows = j if isinstance(j, list) else j.get("data", [])
        print("  rows", len(rows), "fields", list(rows[0])[:12] if rows else None)
        pts = sorted({x.get("publishTime") for x in rows if x.get("publishTime")})
        if pts:
            print("  publishTimes", len(pts), pts[:3], "...", pts[-2:])
        st = sorted({str(x.get("startTime") or x.get("settlementDate")) for x in rows})
        if st:
            print("  target from", st[0], "to", st[-1])
        if "dataProvider" in (rows[0] if rows else {}):
            print("  providers", sorted({x.get("dataProvider") for x in rows}))

# 5. NESO data portal (CKAN): embedded wind & solar forecasts, day-ahead demand forecast history
for q in ("embedded solar wind forecast", "day ahead demand forecast", "interconnector"):
    r = show(f"NESO CKAN search '{q}'", "https://api.neso.energy/api/3/action/package_search", params={"q": q, "rows": 6})
    if r is not None:
        for p in r.json()["result"]["results"]:
            print("  pkg", p["name"], "| n_res", len(p["resources"]), "|",
                  [(x.get("name") or "")[:35] for x in p["resources"]][:3])
print("done")
