"""Check of the A44 parser fix (7 Dec 2026): for DE_LU and AT, count TimeSeries per classification sequence in the
plain A44 response and compare the fixed parser (sequence 1) with Energy-Charts (SDAC) and with the old parse (all
series). Prints counts and match shares only, no prices."""
import os, re, sys
import pandas as pd, requests
sys.path.insert(0, "collectors")
import entsoe_api
import collect_europe_fundamentals as C
TOK = os.environ["ENTSOE_TOKEN"]
EC = {"DE_LU": "DE-LU", "AT": "AT", "FR": "FR"}


def old_parse(raw):
    src = re.sub(rb"<classificationSequence_AttributeInstanceComponent\.position>\d+</classificationSequence_AttributeInstanceComponent\.position>", b"", raw)
    return C.parse_price(src)


for zone in ("DE_LU", "AT", "FR"):
    for p0, p1, d0, d1 in (("202409012200", "202409082200", "2024-09-02", "2024-09-08"),
                           ("202503012300", "202503082300", "2025-03-02", "2025-03-08"),
                           ("202611302300", "202612062300", "2026-12-01", "2026-12-06")):
        raw = entsoe_api.fetch(TOK, {"documentType": "A44", "in_Domain": C.ZONES[zone], "out_Domain": C.ZONES[zone],
                                     "periodStart": p0, "periodEnd": p1})
        txt = raw.decode()
        seqs = re.findall(r"<classificationSequence_AttributeInstanceComponent\.position>(\d+)<", txt)
        fixed, old = C.parse_price(raw), old_parse(raw)
        j = requests.get("https://api.energy-charts.info/price", params={"bzn": EC[zone], "start": d0, "end": d1}, timeout=60).json()
        ec = pd.Series(j["price"], index=pd.to_datetime(j["unix_seconds"], unit="s", utc=True), dtype=float).resample("1h").mean()
        def eq(a, b):
            k = a.index.intersection(b.index)
            return f"{((a[k] - b[k]).abs() < 0.11).mean():.3f} (n={len(k)})"
        print(zone, p0[:8], "series", txt.count("<TimeSeries>"), "seq", sorted(set(seqs)), "fixed=EC", eq(fixed, ec),
              "old=EC", eq(old, ec), flush=True)
