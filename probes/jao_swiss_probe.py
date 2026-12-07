"""Swiss-border daily explicit auctions (Best-inputs thread, 7 Dec 2026). The JAO API needs a token (401 without);
this probe checks the ENTSO-E copies instead: A25/B05 explicit allocation results (allocated capacity + auction price)
and A31 offered capacity (explicit, daily), per Swiss border and direction. Prints counts, units, resolutions, time
ranges and document creation times only (public logs), never prices or volumes."""
import os, re, sys
from datetime import datetime, timezone
import xml.etree.ElementTree as ET
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "collectors"))
from entsoe_api import fetch

TOK = os.environ["ENTSOE_TOKEN"]
EIC = {"CH": "10YCH-SWISSGRIDZ", "DE": "10Y1001A1001A82H", "FR": "10YFR-RTE------C",
       "IT": "10YIT-GRTN-----B", "AT": "10YAT-APG------L"}


def summarise(raw):
    if raw is None:
        return "no data"
    if isinstance(raw, list):
        raw = raw[0]
    root = ET.fromstring(raw)
    ns = root.tag.split("}")[0] + "}"
    created = root.findtext(f"{ns}createdDateTime")
    ts = root.findall(f"{ns}TimeSeries")
    res, units, starts, ends, npts, fields = set(), set(), [], [], 0, set()
    for t in ts:
        for c in t:
            tag = c.tag.split("}")[1]
            if "Unit" in tag or "unit" in tag:
                units.add(f"{tag}={c.text}")
            if tag in ("businessType", "auction.type", "contract_MarketAgreement.type", "auction.category"):
                fields.add(f"{tag}={c.text}")
        for p in t.findall(f"{ns}Period"):
            res.add(p.findtext(f"{ns}resolution"))
            ti = p.find(f"{ns}timeInterval")
            starts.append(ti.findtext(f"{ns}start")); ends.append(ti.findtext(f"{ns}end"))
            pts = p.findall(f"{ns}Point")
            npts += len(pts)
            if pts:
                fields |= {x.tag.split('}')[1] for x in pts[0]}
    return (f"type={root.tag.split('}')[1]} created={created} series={len(ts)} points={npts} res={sorted(res)} "
            f"units={sorted(units)} fields={sorted(fields)} from={min(starts) if starts else '-'} to={max(ends) if ends else '-'}")


print("now UTC", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"))
pairs = [("DE", "CH"), ("CH", "DE"), ("FR", "CH"), ("CH", "FR"), ("IT", "CH"), ("CH", "IT"), ("AT", "CH"), ("CH", "AT")]
windows = [("202612050000", "202612080000"), ("202001010000", "202001030000"), ("201601010000", "201601030000")]
for a, b in pairs:
    for s, e in windows:
        for name, params in [
            ("A25/B05 allocation", {"documentType": "A25", "businessType": "B05", "contract_MarketAgreement.Type": "A01"}),
            ("A31 offered explicit", {"documentType": "A31", "auction.Type": "A02", "contract_MarketAgreement.Type": "A01"}),
        ]:
            p = dict(params, in_Domain=EIC[b], out_Domain=EIC[a], periodStart=s, periodEnd=e)
            try:
                out = summarise(fetch(TOK, p, tries=2))
            except Exception as ex:
                out = "ERR " + re.sub(r"securityToken=\S+", "***", str(ex))[:160]
            print(f"{a}>{b} {s[:8]} {name}: {out}")
