"""Check of the A44 parser fix (7 Dec 2026): for DE_LU and AT, compare the fixed parse_price (sequence 1 only) with
each sequence fetched on its own. Prints counts and match shares only, no prices."""
import os, sys
sys.path.insert(0, "collectors")
import entsoe_api
from collect_europe_fundamentals import parse_price, ZONES as EIC
TOK = os.environ["ENTSOE_TOKEN"]
for zone in ("DE_LU", "AT", "FR"):
    for p0, p1 in (("202409012200", "202409082200"), ("202503012300", "202503082300"), ("202611302300", "202612062300")):
        base = {"documentType": "A44", "in_Domain": EIC[zone], "out_Domain": EIC[zone], "periodStart": p0, "periodEnd": p1}
        fixed = parse_price(entsoe_api.fetch(TOK, base))
        out = [zone, p0[:8], "fixed", len(fixed)]
        for seq in ("1", "2"):
            q = dict(base, **{"contract_MarketAgreement.type": "A01",
                              "classificationSequence_AttributeInstanceComponent.position": seq})
            try:
                s = parse_price(entsoe_api.fetch(TOK, q)) if zone != "FR" else fixed
            except Exception as e:  # noqa: BLE001
                out += [f"seq{seq} error {type(e).__name__}"]; continue
            j = fixed.index.intersection(s.index)
            out += [f"seq{seq} n={len(s)} equal={((fixed[j] - s[j]).abs() < 0.01).mean():.3f}" if len(j) else f"seq{seq} n={len(s)}"]
        print(*out, flush=True)
