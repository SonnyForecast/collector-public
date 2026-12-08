"""JAO auction API structure for Swiss-border daily auctions (Best-inputs thread, 8 Dec 2026).
Logs field names, types, counts and corridor codes only (no values)."""
import json, os, requests
H = {"AUTH_API_KEY": os.environ["JAO_TOKEN"]}
B = "https://api.jao.eu/OWSMP/"


def get(ep, **p):
    r = requests.get(B + ep, headers=H, params=p, timeout=120)
    print(ep, p, "HTTP", r.status_code, "bytes", len(r.content), flush=True)
    return r.json() if r.ok else None


def shape(x, pre="", depth=0):
    if depth > 4:
        return
    if isinstance(x, list):
        print(f"{pre}[list n={len(x)}]")
        if x:
            shape(x[0], pre + "  ", depth + 1)
    elif isinstance(x, dict):
        for k, v in x.items():
            t = type(v).__name__
            print(f"{pre}{k}: {t}" + (f" n={len(v)}" if isinstance(v, (list, dict)) else ""))
            if isinstance(v, (list, dict)):
                shape(v, pre + "  ", depth + 1)


c = get("getcorridors")
if c:
    codes = sorted({(d.get("value") or d.get("corridorCode") or str(d)) if isinstance(d, dict) else str(d) for d in c})
    print("Swiss corridors:", [x for x in codes if "CH" in x])
h = get("gethorizons"); print("horizons:", h)
for cor in ("CH-FR", "FR-CH", "CH-DE", "IT-CH"):
    a = get("getauctions", corridor=cor, horizon="Daily", fromdate="2026-12-04", todate="2026-12-06")
    if a:
        print(cor, "auctions:", len(a), "ids:", [d.get("identification") for d in a][:5])
        if cor == "CH-FR":
            shape(a[0])
            # which product fields exist and how many products per day
            for d in a:
                prods = d.get("results") or d.get("products") or []
                print(" ", d.get("identification"), "marketPeriodStart", d.get("marketPeriodStart"),
                      "n results", len(prods), "cancelled", d.get("cancelled"))
a = get("getauctions", corridor="CH-FR", horizon="Daily", fromdate="2016-01-04", todate="2016-01-05")
print("2016 history:", None if a is None else len(a))
