"""Why are some Swiss-border A25 days missing? (Best-inputs thread, 8 Dec 2026). Logs counts / codes only, no values."""
import os, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
import xml.etree.ElementTree as ET
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "collectors"))
import entsoe_api as E
import collect_entsoe_borders as B

tok = os.environ["ENTSOE_TOKEN"]
CASES = [("2026-12-05", "CH", "FR"), ("2026-12-05", "FR", "CH"), ("2026-12-06", "CH", "FR"), ("2026-11-27", "CH", "IT"),
         ("2026-11-06", "CH", "DE_LU"), ("2026-11-30", "DE_LU", "CH"), ("2026-12-03", "IT", "CH"),
         ("2026-12-04", "CH", "FR")]  # last = a good day for comparison


def describe(doc):
    root = ET.fromstring(doc)
    out = []
    for ts in E.children(root, "TimeSeries"):
        g = lambda n: (E.find(ts, n).text if E.find(ts, n) is not None else "-")
        pers = E.children(ts, "Period")
        npts = sum(len(E.children(p, "Point")) for p in pers)
        nprice = sum(E.find(p, "price.amount") is not None for per in pers for p in E.children(per, "Point"))
        res = ",".join(sorted({E.find(p, "resolution").text for p in pers}))
        out.append(f"auction.type={g('auction.type')} contract={g('contract_MarketAgreement.type')} "
                   f"business={g('businessType')} category={g('auction.category')} classSeq="
                   f"{g('classificationSequence_AttributeInstanceComponent.position')} res={res} points={npts} "
                   f"withprice={nprice}")
    return out


for day, a, b in CASES:
    t0 = datetime.fromisoformat(day).replace(tzinfo=timezone.utc) - timedelta(hours=1)
    t1 = t0 + timedelta(days=1)
    for label, extra in (("as collector", {}), ("no contract filter", None)):
        p = dict(B.KINDS["alloc"], in_Domain=B.eic(b, t0), out_Domain=B.eic(a, t0),
                 periodStart=B.ymdhm(t0), periodEnd=B.ymdhm(t1))
        if extra is None:
            p.pop("contract_MarketAgreement.Type")
        try:
            raw = E.fetch(tok, p)
        except Exception as ex:
            print(day, f"{a}>{b}", label, "ERROR", str(ex)[:150]); continue
        docs = raw if isinstance(raw, list) else [raw]
        if not raw:
            print(day, f"{a}>{b}", label, "no matching data"); continue
        for d in docs:
            for line in describe(d):
                print(day, f"{a}>{b}", label, line)
        print(day, f"{a}>{b}", label, "parsed hours with mw:", len(B.parse(raw)))
