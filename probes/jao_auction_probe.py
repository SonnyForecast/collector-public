"""JAO auction API: product-hour labels on DST days, time-field formats, 31-day window (Best-inputs, 8 Dec 2026).
Logs labels / formats / counts only (no prices or capacities)."""
import os, re, time, requests
H = {"AUTH_API_KEY": os.environ["JAO_TOKEN"]}
B = "https://api.jao.eu/OWSMP/"


def get(**p):
    t = time.time(); r = requests.get(B + "getauctions", headers=H, params=p, timeout=120)
    print(p, "HTTP", r.status_code, f"{time.time()-t:.1f}s", flush=True)
    return r.json() if r.ok else None


for d0, d1 in (("2026-10-24", "2026-10-26"), ("2026-03-28", "2026-03-30"), ("2018-10-27", "2018-10-29")):
    a = get(corridor="CH-DE", horizon="Daily", fromdate=d0, todate=d1)
    for x in a or []:
        hrs = [r["productHour"] for r in x["results"]]
        print(x["identification"], x["marketPeriodStart"], x["marketPeriodStop"], "n", len(hrs), hrs[:3], hrs[-3:],
              "products", len(x["products"]))
        print("  times:", {k: re.sub(r"\d", "9", str(x.get(k))) for k in ("lastDataUpdate", "provisionalAuctionresult",
                                                                            "bidGateClosure")})
        print("  delta provisional - bidGateClosure:", x.get("bidGateClosure"), x.get("provisionalAuctionresult"),
              x.get("lastDataUpdate"))
a = get(corridor="CH-IT", horizon="Daily", fromdate="2026-11-01", todate="2026-12-01")
print("31-day window:", None if a is None else len(a))
for x in (a or [])[:3]:
    print("  CH-IT", x["identification"], "bidGateClosure", x["bidGateClosure"], "provisional",
          x["provisionalAuctionresult"], "lastUpdate", x["lastDataUpdate"], "n", len(x["results"]))
a = get(corridor="CH-AT", horizon="Daily", fromdate="2026-12-07", todate="2026-12-08")
for x in a or []:
    print("  CH-AT", x["identification"], "n results", len(x["results"]), [r["productHour"] for r in x["results"]][:3])
