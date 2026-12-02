"""Probe 15-min intraday-auction (IDA) price sources for DE-LU / NL / BE (spot-ensemble task 17).

Public logs: prints only HTTP status, series names, row counts, resolutions and date ranges, never values.
  1. Energy-Charts API: paths / parameters that mention price or intraday (openapi.json).
  2. Energy-Charts chart-data JSON (website), a few candidate URLs: status + series names.
  3. ENTSO-E A44 for one day in Jul 2024 and Nov 2026: contract types A01 / A07, sequence positions 1-4.
"""
import os
import sys

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "collectors"))
from entsoe_api import fetch, find, children, local  # noqa: E402
import xml.etree.ElementTree as ET  # noqa: E402

H = {"User-Agent": "research-collector"}


def ec_api():
    try:
        d = requests.get("https://api.energy-charts.info/openapi.json", timeout=60, headers=H).json()
    except Exception as e:  # noqa: BLE001
        print("EC openapi failed", type(e).__name__); return
    for p, v in d.get("paths", {}).items():
        for m, o in v.items():
            pars = [(x.get("name"), (x.get("schema") or {}).get("enum")) for x in o.get("parameters", [])]
            txt = (p + str(o.get("summary")) + str(o.get("description"))).lower()
            if any(k in txt for k in ("price", "intraday", "auction")):
                print("EC API", m.upper(), p, "|", o.get("summary"), "|", pars)
                desc = (o.get("description") or "").replace("\n", " ")
                print("   desc:", desc[:600])


def ec_variants():
    base = "https://api.energy-charts.info/price"
    for extra in ({}, {"market": "intraday"}, {"market": "ida1"}, {"type": "intraday_auction"}):
        for bzn in ("DE-LU",):
            p = {"bzn": bzn, "start": "2024-07-10", "end": "2024-07-10", **extra}
            try:
                r = requests.get(base, params=p, timeout=60, headers=H)
                j = r.json() if r.ok else {}
                print("EC price", extra, r.status_code, "n", len(j.get("price", []) or []), "keys", list(j)[:8],
                      "lic", str(j.get("license_info", ""))[:60])
            except Exception as e:  # noqa: BLE001
                print("EC price", extra, "error", type(e).__name__)


def ec_charts():
    urls = []
    for c in ("de", "nl", "be"):
        urls += [f"https://www.energy-charts.info/charts/price_spot_market/data/{c}/week_2024_28.json",
                 f"https://www.energy-charts.info/charts/price_spot_market/data/{c}/week_15min_2024_28.json",
                 f"https://www.energy-charts.info/charts/price_spot_market/data/{c}/month_2024_07.json",
                 f"https://www.energy-charts.info/charts/price_spot_market/data/{c}/week_2016_28.json"]
    for u in urls:
        try:
            r = requests.get(u, timeout=60, headers=H)
            names = []
            if r.ok:
                j = r.json()
                items = j if isinstance(j, list) else [j]
                for it in items:
                    if isinstance(it, dict):
                        n = it.get("name")
                        if isinstance(n, list):
                            n = "/".join(str(x.get("en", x)) if isinstance(x, dict) else str(x) for x in n)
                        elif isinstance(n, dict):
                            n = n.get("en") or str(n)
                        data = it.get("data") or it.get("values") or []
                        names.append(f"{n} [{len(data) if hasattr(data, '__len__') else '?'}]")
            print("EC chart", u.split("/data/")[-1], r.status_code, names[:20])
        except Exception as e:  # noqa: BLE001
            print("EC chart", u.split("/data/")[-1], "error", type(e).__name__)


EIC = {"DE_LU": "10Y1001A1001A82H", "NL": "10YNL----------L", "BE": "10YBE----------2"}


def summarize(xml):
    root = ET.fromstring(xml)
    out = []
    for ts in children(root, "TimeSeries"):
        ct = find(ts, "contract_MarketAgreement.type")
        seq = find(ts, "classificationSequence_AttributeInstanceComponent.position")
        for per in children(ts, "Period"):
            st = find(per, "start").text
            res = find(per, "resolution").text
            n = len(children(per, "Point"))
            out.append(f"ct={ct.text if ct is not None else '-'} seq={seq.text if seq is not None else '-'} {st} {res} n={n}")
    return out


def entsoe():
    tok = os.environ.get("ENTSOE_TOKEN")
    if not tok:
        print("no ENTSOE_TOKEN"); return
    for day, nxt in (("202407092200", "202407102200"), ("202411042300", "202411052300"),
                     ("202611292300", "202611302300")):
        for z, e in EIC.items():
            for ct in ("A01", "A07"):
                for pos in (None, "1", "2", "3", "4"):
                    p = {"documentType": "A44", "in_Domain": e, "out_Domain": e, "periodStart": day,
                         "periodEnd": nxt, "contract_MarketAgreement.type": ct}
                    if pos:
                        p["classificationSequence_AttributeInstanceComponent.position"] = pos
                    try:
                        x = fetch(tok, p, tries=2)
                        s = summarize(x) if x else ["no data"]
                    except Exception as ex:  # noqa: BLE001
                        s = [f"error {str(ex)[:120]}"]
                    print("ENTSOE", day[:8], z, ct, pos or "-", "|", " ; ".join(s[:6]))


def ec15():
    """DE 15-min chart files across years: which auction series exist, their non-null counts, and licence-like keys."""
    for y, w in ((2015, 10), (2015, 28), (2016, 28), (2019, 28), (2021, 28), (2023, 28), (2024, 20), (2024, 26),
                 (2025, 28), (2025, 42), (2026, 47)):
        u = f"https://www.energy-charts.info/charts/price_spot_market/data/de/week_15min_{y}_{w:02d}.json"
        try:
            r = requests.get(u, timeout=60, headers=H)
            if not r.ok:
                print("EC15", y, w, r.status_code); continue
            j = r.json()
            items = j if isinstance(j, list) else [j]
            keys = set()
            for it in items:
                if not isinstance(it, dict):
                    continue
                keys |= set(it)
                n = it.get("name")
                if isinstance(n, list):
                    n = "/".join(str(x.get("en", x)) if isinstance(x, dict) else str(x) for x in n)
                elif isinstance(n, dict):
                    n = n.get("en") or str(n)
                if any(k in str(n).lower() for k in ("auction", "auktion")):
                    d = it.get("data") or []
                    nn = sum(v is not None for v in d) if isinstance(d, list) else "?"
                    print("EC15", y, w, n, "len", len(d) if isinstance(d, list) else "?", "nonnull", nn)
            xs = [it for it in items if isinstance(it, dict) and "xAxisValues" in it]
            print("EC15", y, w, "keys", sorted(keys)[:25], "x-axis", len(xs[0]["xAxisValues"]) if xs else "-")
            for k in ("license", "license_info", "copyright", "source", "sources"):
                for it in items[:3]:
                    if isinstance(it, dict) and k in it:
                        print("EC15", y, w, "meta", k, str(it[k])[:200])
        except Exception as e:  # noqa: BLE001
            print("EC15", y, w, "error", type(e).__name__)


def nordpool():
    base = "https://dataportal-api.nordpoolgroup.com/api/"
    tries = [("IntradayAuctionPrices", {"date": "2024-07-10", "market": m, "deliveryArea": a, "currency": "EUR"})
             for m in ("IDA1", "SIDC_IntradayAuction1", "IntradayAuction1", "SIDC-IDA1") for a in ("NL", "BE", "GER")]
    tries += [("DayAheadPrices", {"date": "2024-07-10", "market": "DayAhead", "deliveryArea": "NL", "currency": "EUR"}),
              ("DayAheadPrices", {"date": "2024-07-10", "market": "SIDC_IntradayAuction1", "deliveryArea": "NL",
                                  "currency": "EUR"}),
              ("DayAheadPrices", {"date": "2024-07-10", "market": "IDA1", "deliveryArea": "NL", "currency": "EUR"}),
              ("AuctionPrices", {"date": "2024-07-10", "market": "IDA1", "deliveryArea": "NL", "currency": "EUR"})]
    for ep, p in tries:
        try:
            r = requests.get(base + ep, params=p, timeout=60, headers=H)
            info = ""
            if r.ok and r.content:
                j = r.json()
                info = f"keys {list(j)[:10] if isinstance(j, dict) else type(j).__name__}"
                if isinstance(j, dict):
                    for k in ("multiAreaEntries", "prices", "rows"):
                        if k in j:
                            info += f" {k}={len(j[k])}"
            print("NP", ep, p["market"], p["deliveryArea"], r.status_code, info, r.text[:120] if not r.ok else "")
        except Exception as e:  # noqa: BLE001
            print("NP", ep, p["market"], p["deliveryArea"], "error", type(e).__name__)


if __name__ == "__main__":
    parts = sys.argv[1:] or ["api", "variants", "charts", "entsoe"]
    if "api" in parts: ec_api()
    if "variants" in parts: ec_variants()
    if "charts" in parts: ec_charts()
    if "entsoe" in parts: entsoe()
    if "ec15" in parts: ec15()
    if "nordpool" in parts: nordpool()
