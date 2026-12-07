"""JAO auction data for Swiss-border daily explicit auctions (Best-inputs thread, 7 Dec 2026): which endpoints answer
without / with a token, corridor names, field names, history depth and result times. Prints status codes, counts,
field names and timestamps only (public logs), never prices or volumes."""
import os
from datetime import datetime, timezone
import requests

KEY = os.environ.get("JAO_API_KEY", "")
S = requests.Session(); S.headers["User-Agent"] = "collector-public probe"


def get(url, params=None, key=False):
    h = {"AUTH_API_KEY": KEY} if key and KEY else {}
    try:
        r = S.get(url, params=params, headers=h, timeout=120)
    except Exception as e:
        return None, f"ERR {type(e).__name__}"
    ct = r.headers.get("content-type", "")
    j = None
    if "json" in ct:
        try:
            j = r.json()
        except Exception:
            pass
    return j, f"HTTP {r.status_code} len={len(r.content)} ct={ct[:30]}"


def keys(x, depth=0):
    if isinstance(x, list):
        return f"list[{len(x)}]" + (" of " + keys(x[0], depth) if x else "")
    if isinstance(x, dict) and depth < 3:
        return "{" + ", ".join(f"{k}: {keys(v, depth + 1)}" for k, v in x.items()) + "}"
    return type(x).__name__


print("now UTC", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"), "key set:", bool(KEY))
API = "https://api.jao.eu/OWSMP/"
for key in ([False, True] if KEY else [False]):
    j, st = get(API + "getcorridors", key=key)
    print("getcorridors key", key, st)
    if isinstance(j, list):
        names = [x.get("value") if isinstance(x, dict) else x for x in j]
        print("  corridors with CH:", [n for n in names if n and "CH" in str(n)])
    j, st = get(API + "gethorizons", key=key)
    print("gethorizons key", key, st, [x.get("value") for x in j] if isinstance(j, list) else "")
    for corr in ["CH-DE", "DE-CH", "CH-FR", "CH-IT", "AT-CH"]:
        for frm, to in [("2026-12-01", "2026-12-07"), ("2019-01-01", "2019-01-03"), ("2015-01-01", "2015-01-03")]:
            j, st = get(API + "getauctions", {"corridor": corr, "fromdate": frm, "todate": to, "horizon": "Daily"}, key)
            n = len(j) if isinstance(j, list) else "-"
            print(f"getauctions {corr} {frm}..{to} key {key}: {st} n={n}")
            if isinstance(j, list) and j and frm.startswith("2026"):
                print("  fields:", keys(j[0]))
                ts = {k: v for k, v in j[0].items() if isinstance(v, str) and ("Date" in k or "date" in k or "Time" in k)}
                for a in j[:7]:
                    print("  times:", {k: v for k, v in a.items() if k in ts})
# website endpoints (guesses)
for u in ["https://www.jao.eu/api/v1/auction/calls/getcorridors", "https://www.jao.eu/auctions",
          "https://publicationtool.jao.eu/core/api/data/lta"]:
    j, st = get(u)
    print("web", u.split('//')[1][:60], st)
