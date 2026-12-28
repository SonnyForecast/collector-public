"""Print the CH day-ahead prices of one delivery day from ENTSO-E (A44). Usage: python probes/prices_for_day.py
2026-11-26 [ZONE] [1|2] [--count]   (default CH; quarter-hours averaged to hours; --count: only the number of intervals
received and expected for the 23 / 24 / 25 h day, no prices)"""
import os, re, sys
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
sys.path.insert(0, "collectors")
import entsoe_api
from entsoe_api import EIC

COUNT = "--count" in sys.argv
if COUNT:
    sys.argv.remove("--count")
D = date.fromisoformat(sys.argv[1]); zone = sys.argv[2] if len(sys.argv) > 2 else "CH"
# delivery day = Zurich / Brussels calendar day (23 or 25 hours on clock-change days)
t0, t1 = (datetime(d.year, d.month, d.day, tzinfo=ZoneInfo("Europe/Zurich")).astimezone(timezone.utc)
          for d in (D, D + timedelta(days=1)))
# sequence 1 = the coupled day-ahead auction (SDAC); DE/AT also carry EXAA as sequence 2 (pass "2" as 3rd argument)
seq = sys.argv[3] if len(sys.argv) > 3 else "1"
p = {"documentType": "A44", "in_Domain": EIC[zone], "out_Domain": EIC[zone],
     "periodStart": t0.strftime("%Y%m%d%H%M"), "periodEnd": t1.strftime("%Y%m%d%H%M")}
if COUNT:
    import collect_entsoe_exaa as c
    p["contract_MarketAgreement.type"] = "A01"
    if zone in ("DE_LU", "AT"):
        p["classificationSequence_AttributeInstanceComponent.position"] = seq
    rows = c.parse_prices(entsoe_api.fetch(os.environ["ENTSOE_TOKEN"], p, tries=2))
    day = {(t, r) for t, r, _ in rows if t0 <= t < t1}
    res = min((r for _, r in day), default=0)
    got = sum(r == res for _, r in day)
    want = int((t1 - t0).total_seconds() / 60 / res) if res else None
    print(f"COUNT {zone} seq {seq} {D}: {got} of {want} intervals, {res} min, {len(rows)} rows in the answer")
    sys.exit(0 if res and got == want else 1)
x = entsoe_api.fetch(os.environ["ENTSOE_TOKEN"], p, tries=2)
txt = x.decode() if isinstance(x, bytes) else str(x or "")
# split by TimeSeries: a series with classificationSequence position 2 is EXAA (DE/AT); without it or with 1, SDAC
series = re.findall(r"<TimeSeries>(.*?)</TimeSeries>", txt, flags=re.S)
pick = []
for t in series:
    pos = re.findall(r"<classificationSequence_AttributeInstanceComponent\.position>(\d+)<", t)
    if (pos[0] if pos else "1") == seq:
        pick.append(t)
txt = pick[0] if pick else ""                     # one series (several would mix resolutions)
res = re.findall(r"<resolution>([^<]+)</resolution>", txt)
pts = [(int(a), float(b)) for a, b in re.findall(r"<position>(\d+)</position>\s*<price\.amount>([^<]+)</price\.amount>", txt)]
print("series", len(series), "picked", len(pick), "resolution", res[:2], "points", len(pts))
if pts:
    per_h = 4 if res and res[0] == "PT15M" else 1
    vals = dict(pts); n = max(vals)
    filled, last = [], None
    for i in range(1, n + 1):                      # A03 curve: a missing position repeats the previous value
        last = vals.get(i, last); filled.append(last)
    hours = [sum(filled[h * per_h:(h + 1) * per_h]) / per_h for h in range(len(filled) // per_h)]
    print("PRICES", zone + ("" if seq == "1" else f"_seq{seq}"), D, ",".join(f"{v:.3f}" for v in hours))
