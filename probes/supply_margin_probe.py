"""Supply-margin collectors (task 77), dry run 2: why does A71 (installed capacity per production unit) answer nothing?
Tries request variants and prints ENTSO-E's acknowledgement reason (no data values; counts and tag names only)."""
import os, re, sys
from datetime import date
import requests
sys.path.insert(0, "collectors")
import entsoe_api
import collect_europe_fundamentals as cef

tok = os.environ.get("ENTSOE_TOKEN")
if not tok:
    print("SKIPPED: no ENTSOE_TOKEN"); sys.exit(0)


def raw(params):
    r = requests.get(entsoe_api.API, params=dict(params, securityToken=tok), timeout=180)
    body = r.content
    if body[:2] == b"PK":
        return f"HTTP {r.status_code} zip", None
    reason = re.findall(rb"<text>(.*?)</text>", body, re.S)
    if reason:
        return f"HTTP {r.status_code} ack: {reason[0].decode()[:160].strip()}", None
    ts = body.count(b"<TimeSeries>")
    tags = sorted(set(t.decode() for t in re.findall(rb"<([A-Za-z_.]+)[ >]", body)))
    return f"HTTP {r.status_code} {len(body)} bytes, {ts} TimeSeries", tags


FR = cef.ZONES["FR"]
variants = {
    "A71 A33 FR 2026 (as collector)": {"documentType": "A71", "processType": "A33", "in_Domain": FR,
                                       "periodStart": "202601010000", "periodEnd": "202612310000"},
    "A71 A33 FR 2026 local-year bounds": {"documentType": "A71", "processType": "A33", "in_Domain": FR,
                                          "periodStart": "202512312300", "periodEnd": "202612312300"},
    "A71 A33 FR 2026 psrType B14": {"documentType": "A71", "processType": "A33", "in_Domain": FR, "psrType": "B14",
                                    "periodStart": "202512312300", "periodEnd": "202612312300"},
    "A71 A33 FR 2024": {"documentType": "A71", "processType": "A33", "in_Domain": FR,
                        "periodStart": "202312312300", "periodEnd": "202412312300"},
    "A71 A33 FR 2021": {"documentType": "A71", "processType": "A33", "in_Domain": FR,
                        "periodStart": "202012312300", "periodEnd": "202112312300"},
    "A71 A33 DE_LU 2026 psr B14": {"documentType": "A71", "processType": "A33", "in_Domain": cef.ZONES["DE_LU"],
                                   "psrType": "B02", "periodStart": "202512312300", "periodEnd": "202612312300"},
    "A95 B11 FR units master data (BiddingZone_Domain)": {"documentType": "A95", "businessType": "B11",
                                   "BiddingZone_Domain": FR, "Implementation_DateAndOrTime": date.today().isoformat()},
    "A95 B11 FR units master data (biddingZone_Domain)": {"documentType": "A95", "businessType": "B11",
                                   "biddingZone_Domain": FR, "Implementation_DateAndOrTime": date.today().isoformat()},
    "A73 A16 FR one day (per-unit generation)": {"documentType": "A73", "processType": "A16", "in_Domain": FR,
                                   "periodStart": "202611290000", "periodEnd": "202611300000"},
}
for k, p in variants.items():
    try:
        msg, tags = raw(p)
    except Exception as e:
        msg, tags = f"FAILED {entsoe_api._scrub(e)[:120]}", None
    print(f"{k}: {msg}")
    if tags:
        print("   tags:", ", ".join(tags)[:600])
