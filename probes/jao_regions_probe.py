"""JAO Nordic flow-based and Italy-North (IBWT) publication tools (Best-inputs thread, 7 Dec 2026): which endpoints
answer, field names, rows per day, lastModifiedOn, history start. Counts / names / timestamps only (public logs)."""
from datetime import date, datetime, timedelta, timezone
import zoneinfo, requests
S = requests.Session(); S.headers["User-Agent"] = "collector-public probe"
TZ = zoneinfo.ZoneInfo("Europe/Berlin")


def win(d):
    t0 = datetime(d.year, d.month, d.day, tzinfo=TZ).astimezone(timezone.utc)
    t1 = (datetime(d.year, d.month, d.day, tzinfo=TZ) + timedelta(days=1)).astimezone(timezone.utc)
    f = "%Y-%m-%dT%H:%M:%S.000Z"
    return {"FromUtc": t0.strftime(f), "ToUtc": t1.strftime(f)}


print("now UTC", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"))
EP = {"nordic": ["maxNetPos", "maxExchanges", "maxBex", "netPos", "fbDomainShadowPrice", "borderFlowSDAC",
                 "finalComputation", "initialComputation", "atc", "shadowPrices"],
      "ibwt": ["CCR_FinalTtcNtc", "DA_atc", "CCR_forecasted", "CCR_allocationConstraint"]}
for reg, eps in EP.items():
    for ep in eps:
        for d in [date(2026, 12, 8), date(2026, 12, 6), date(2025, 1, 15), date(2023, 1, 15), date(2021, 1, 15)]:
            q = {**win(d), "Skip": 0, "Take": 50}
            try:
                r = S.get(f"https://publicationtool.jao.eu/{reg}/api/data/{ep}", params=q, timeout=120)
                if r.status_code != 200:
                    print(f"{reg} {ep} {d}: HTTP {r.status_code}"); continue
                j = r.json(); rows = j.get("data", [])
                tot = j.get("totalRowsWithFilter") or j.get("totalRows")
                print(f"{reg} {ep} {d}: rows {len(rows)} total {tot} lastModifiedOn {j.get('lastModifiedOn')} "
                      f"fields {list(rows[0])[:40] if rows else []}")
            except Exception as e:
                print(f"{reg} {ep} {d}: ERR {type(e).__name__}")
