"""CZ A44 structure check (7 Dec 2026): stored CZ prices differ from Energy-Charts on most days since 2 Dec. Lists each
TimeSeries of the plain A44 response (sequence, contract type, resolution, period start, point count) and how well each
series alone matches Energy-Charts per day. Counts and match shares only, no prices."""
import os, re, sys
import xml.etree.ElementTree as ET
import pandas as pd, requests
sys.path.insert(0, "collectors")
import entsoe_api as A
import collect_europe_fundamentals as C
TOK = os.environ["ENTSOE_TOKEN"]
raw = A.fetch(TOK, {"documentType": "A44", "in_Domain": C.ZONES["CZ"], "out_Domain": C.ZONES["CZ"],
                    "periodStart": "202611292300", "periodEnd": "202612072300"})
j = requests.get("https://api.energy-charts.info/price", params={"bzn": "CZ", "start": "2026-11-30", "end": "2026-12-08"}, timeout=60).json()
ec = pd.Series(j["price"], index=pd.to_datetime(j["unix_seconds"], unit="s", utc=True), dtype=float)
root = ET.fromstring(raw)
for n, ts in enumerate(A.children(root, "TimeSeries")):
    f = lambda k: (A.find(ts, k).text if A.find(ts, k) is not None else "-")
    for per in A.children(ts, "Period"):
        st = pd.Timestamp(A.find(per, "start").text); en = pd.Timestamp(A.find(per, "end").text)
        res = A.find(per, "resolution").text; step = pd.Timedelta(minutes=int(res[2:-1]))
        pts = {int(A.find(p, "position").text): float(A.find(p, "price.amount").text) for p in A.children(per, "Point")}
        vals, last = {}, None
        for i in range(1, int((en - st) / step) + 1):
            last = pts.get(i, last)
            if last is not None: vals[st + (i - 1) * step] = last
        s = pd.Series(vals, dtype=float)
        e = ec.reindex(s.index) if step == pd.Timedelta(minutes=15) else ec.resample("1h").mean().reindex(s.index)
        ok = ((s - e).abs() < 0.11).mean()
        print(f"ts{n} seq {f('classificationSequence_AttributeInstanceComponent.position')} contract "
              f"{f('contract_MarketAgreement.type')} curve {f('curveType')} {res} start {st:%Y-%m-%d %H:%M} points "
              f"{len(pts)}/{len(s)} match EC {ok:.2f}", flush=True)
fixed = C.parse_price(raw); h = ec.resample("1h").mean().reindex(fixed.index)
print("parse_price per day match:", ((fixed - h).abs() < 0.11).groupby(fixed.index.date).mean().round(2).to_dict())
