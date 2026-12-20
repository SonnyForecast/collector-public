"""JAO GB interconnector probe (GB borders thread, 20 Dec 2026): which corridors JAO lists with GB, which have Daily
auctions, first auction date, product-hour labels vs market period, and the auction fields (incl. currency).
Prints corridor codes, field names, counts, dates and labels only (public logs), never prices or capacities."""
import os
from datetime import date, timedelta
import requests

TOK = os.environ.get("JAO_TOKEN", "")
H = {"AUTH_API_KEY": TOK}
B = "https://api.jao.eu/OWSMP/"


def get(ep, **p):
    r = requests.get(B + ep, headers=H, params=p, timeout=120)
    return r.status_code, (r.json() if r.status_code == 200 and r.content else None)


st, cors = get("getcorridors")
print("getcorridors", st, type(cors).__name__, len(cors or []))
if cors:
    print("corridor keys", sorted(cors[0].keys()) if isinstance(cors[0], dict) else type(cors[0]).__name__)
codes = []
for c in cors or []:
    v = c.get("value") or c.get("corridorCode") or c.get("code") if isinstance(c, dict) else c
    codes.append(str(v))
gb = [c for c in codes if "GB" in c.upper() or "UK" in c.upper()]
print("all corridor codes:", " ".join(sorted(codes)))
print("GB-like:", gb)
st, hz = get("gethorizons")
print("gethorizons", st, hz if isinstance(hz, list) and len(hz) < 30 else type(hz).__name__)

for cor in gb:
    for d0 in [date(2026, 12, 15), date(2024, 6, 1), date(2022, 3, 1), date(2021, 1, 2)]:
        st, a = get("getauctions", corridor=cor, horizon="Daily", fromdate=d0.isoformat(),
                    todate=(d0 + timedelta(days=1)).isoformat())
        n = len(a or [])
        print(f"{cor} {d0}: HTTP {st}, {n} auctions")
        if n and d0 == date(2026, 12, 15):
            x = a[0]
            print("  auction keys", sorted(x.keys()))
            print("  marketPeriod", x.get("marketPeriodStart"), x.get("marketPeriodStop"), "gate", x.get("bidGateClosure"),
                  "prov", x.get("provisionalAuctionresult"))
            for k in x:
                if "curr" in k.lower() or "unit" in k.lower():
                    print("  field", k, "=", x[k])
            res = x.get("results") or []
            prods = x.get("products") or []
            print("  n results", len(res), "n products", len(prods))
            if res:
                print("  result keys", sorted(res[0].keys()))
                print("  labels", [r.get("productHour") for r in res][:3], "...", [r.get("productHour") for r in res][-2:])
            if prods:
                print("  product keys", sorted(prods[0].keys()))
