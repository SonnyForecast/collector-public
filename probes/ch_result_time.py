"""When are CH day-ahead results for tomorrow public? (6 Dec 2026, post-CH SDAC run design.) Polls every minute
from start until all sources have tomorrow's full day or the time limit, and prints, per source, the first UTC time it
was complete (point counts only, no prices). Sources: ENTSO-E A44 CH, Energy-Charts CH, Nord Pool N2EX UK (GB), and (7 Dec) the EXAA copy on ENTSO-E
(A44 DE-LU, classification sequence 2)."""
import os, re, sys, time
from datetime import datetime, timedelta, timezone
import requests
sys.path.insert(0, "collectors")
import entsoe_api
from entsoe_api import EIC

LIMIT_MIN = int(os.environ.get("LIMIT_MIN", "160"))
now = datetime.now(timezone.utc)
D = (now + timedelta(days=1)).date()
print("delivery day", D, "start", now.strftime("%H:%M:%S"), "UTC", flush=True)
s0 = datetime(D.year, D.month, D.day, tzinfo=timezone.utc) - timedelta(hours=2)   # covers 22:00/23:00 UTC of D-1


def entsoe():
    p = {"documentType": "A44", "in_Domain": EIC["CH"], "out_Domain": EIC["CH"],
         "periodStart": (D - timedelta(days=1)).strftime("%Y%m%d") + "2300", "periodEnd": D.strftime("%Y%m%d") + "2200"}
    x = entsoe_api.fetch(os.environ["ENTSOE_TOKEN"], p, tries=1)
    txt = x.decode() if isinstance(x, bytes) else str(x or "")
    return len(re.findall(r"<price\.amount>", txt))


def exaa():
    p = {"documentType": "A44", "in_Domain": EIC["DE_LU"], "out_Domain": EIC["DE_LU"],
         "periodStart": (D - timedelta(days=1)).strftime("%Y%m%d") + "2300", "periodEnd": D.strftime("%Y%m%d") + "2200"}
    x = entsoe_api.fetch(os.environ["ENTSOE_TOKEN"], p, tries=1)
    txt = x.decode() if isinstance(x, bytes) else str(x or "")
    n = 0
    for ts in re.findall(r"<TimeSeries>.*?</TimeSeries>", txt, flags=re.S):
        if re.search(r"<classificationSequence_AttributeInstanceComponent\.position>2<", ts):
            n += len(re.findall(r"<price\.amount>", ts))
    return n


def ec():
    j = requests.get("https://api.energy-charts.info/price", params={"bzn": "CH", "start": str(D), "end": str(D)}, timeout=30).json()
    return sum(1 for v in (j.get("price") or []) if v is not None)


def n2ex():
    r = requests.get("https://dataportal-api.nordpoolgroup.com/api/DayAheadPrices", timeout=30,
                     params={"date": str(D), "market": "N2EX_DayAhead", "deliveryArea": "UK", "currency": "GBP"})
    if r.status_code != 200 or not r.text.strip():
        return 0
    return len(r.json().get("multiAreaEntries", []))


SRC = {"entsoe_exaa_de_lu_seq2": (exaa, 23), "entsoe_ch": (entsoe, 23), "energy_charts_ch": (ec, 23), "nordpool_n2ex_uk": (n2ex, 23)}
first = {}
t0 = time.time()
while time.time() - t0 < LIMIT_MIN * 60 and len(first) < len(SRC):
    for k, (f, need) in SRC.items():
        if k in first:
            continue
        try:
            n = f()
        except Exception as e:  # noqa: BLE001
            n = -1
        if n >= need:
            first[k] = datetime.now(timezone.utc).strftime("%H:%M:%S")
            print(f"{k}: complete at {first[k]} UTC ({n} points)", flush=True)
    time.sleep(60)   # one poll a minute per source
for k in SRC:
    print("RESULT", D, k, first.get(k, "not within limit"))
