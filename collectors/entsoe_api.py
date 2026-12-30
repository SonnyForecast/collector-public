"""Shared ENTSO-E Transparency Platform REST helpers (token from the ENTSOE_TOKEN secret).

fetch()        GET with retries (429, 5xx, 599 gateway timeouts); returns bytes, or None for "no matching data".
               Zip answers (outage documents) are returned as a list of XML byte strings.
parse_series() TimeSeries/Period/Point documents (load, flows, capacities) -> hourly pd.Series (UTC, interval start).
check_units()  the units a document declares (quantity_Measure_Unit / price_Measure_Unit / currency_Unit) against the
               expected ones; raises on a mismatch so no value in a wrong unit is stored (4 Dec 2026:
               check units such as kW vs kWh / MW vs MWh when fetching).
"""
import io
import re
import time
import zipfile
import xml.etree.ElementTree as ET

import pandas as pd
import requests

API = "https://web-api.tp.entsoe.eu/api"
EIC = {"CH": "10YCH-SWISSGRIDZ", "DE_LU": "10Y1001A1001A82H", "FR": "10YFR-RTE------C",
       "IT_NORTH": "10Y1001A1001A73I", "AT": "10YAT-APG------L", "IT": "10YIT-GRTN-----B",
       "NL": "10YNL----------L", "BE": "10YBE----------2", "CZ": "10YCZ-CEPS-----N", "DK_1": "10YDK-1--------W",
       "DK_2": "10YDK-2--------M", "PL": "10YPL-AREA-----S",
       "ES": "10YES-REE------0", "PT": "10YPT-REN------W"}


def _scrub(msg):
    """Never let the security token reach a log (the logs of the public collector repo are public)."""
    return re.sub(r"securityToken=[^&\s'\"]+", "securityToken=***", str(msg))


def fetch(token, params, tries=6):
    params = dict(params, securityToken=token)
    last, io_err = "", 0
    for i in range(tries):
        try:
            r = requests.get(API, params=params, timeout=180)
        except requests.RequestException as e:
            last = _scrub(e); time.sleep(10 * (i + 1)); continue
        if r.status_code == 200:
            if r.content[:2] == b"PK":                       # zip of XML documents (outages)
                z = zipfile.ZipFile(io.BytesIO(r.content))
                return [z.read(n) for n in z.namelist()]
            if b"Acknowledgement_MarketDocument" in r.content[:400]:
                return None if b"No matching data" in r.content else _raise(r)
            return r.content
        if b"No matching data" in r.content:
            return None
        if r.status_code in (429, 500, 502, 503, 504, 527, 599):   # 527 = gateway interruptedConnection (Dec 2026)
            last = f"{r.status_code}"; time.sleep(15 * (i + 1)); continue
        if r.status_code == 400 and b"I/O error on POST request" in r.content and io_err < 2:
            # server-side fault reported as 400 "An unexpected error occurred: I/O error on POST request for
            # http://usy-tp-dipubli..." (A31 offered capacity at night, 12-14 Dec 2026): the same request works later.
            # At most 2 retries (30 s, 60 s) so callers that split the window and retry stay short.
            io_err += 1; last = "400 I/O error"; time.sleep(30 * io_err); continue
        _raise(r)
    raise RuntimeError(f"ENTSO-E: gave up after {tries} tries ({last})")


def _raise(r):
    reason = re.findall(r"<text>(.*?)</text>", r.text, re.S)
    raise RuntimeError(_scrub(f"ENTSO-E {r.status_code}: {reason[0].strip()[:300] if reason else r.text[-300:]}"))


def local(tag):
    return tag.rsplit("}", 1)[-1]


def find(el, name):
    """First descendant whose local tag name is `name` (namespace-agnostic)."""
    for x in el.iter():
        if local(x.tag) == name:
            return x
    return None


def children(el, name):
    return [x for x in el if local(x.tag) == name]


def period_points(ts, per, value_tag="quantity", full_period=False):
    """[(timestamp, value)] of one Period. Curve type A03 ("variable sized block"): a position without a Point repeats
    the previous value up to the next Point, so runs of equal values are not lost. Fixed 4 Dec 2026:
    PL load forecast 22 Nov 2026 16-18 UTC (constant at the source) was stored as missing hours. Other curve types:
    the Points as listed."""
    start = pd.Timestamp(find(per, "start").text)
    res = find(per, "resolution").text
    step = pd.Timedelta(days=365) if res == "P1Y" else pd.Timedelta(minutes=int(res[2:-1]))
    pts = {int(find(p, "position").text): float(find(p, value_tag).text)
           for p in children(per, "Point")}
    ct = find(ts, "curveType")
    end_el = find(per, "end")
    if ct is None or ct.text != "A03" or end_el is None or not pts or res == "P1Y":
        return [(start + (i - 1) * step, v) for i, v in sorted(pts.items())]
    # fill between Points only: after the last Point the period end may lie beyond what is published so far (newest
    # realised data), so a trailing run is left as before rather than extended into unpublished hours.
    # full_period=True (documents published for a whole period at once, e.g. A61 day-ahead capacities): the last value
    # holds to the period end (5 Dec 2026: CH>DE_LU for 6 Dec had one Point at 07:00 and was stored for 1 of 17 hours)
    n = int((pd.Timestamp(end_el.text) - start) / step)
    if not full_period:
        n = min(n, max(pts))
    out, last = [], None
    for i in range(1, n + 1):
        last = pts.get(i, last)
        if last is not None:
            out.append((start + (i - 1) * step, last))
    return out


UNIT_TAGS = ("quantity_Measure_Unit.name", "price_Measure_Unit.name", "currency_Unit.name")
POWER = {"quantity_Measure_Unit.name": {"MAW"}}                 # MW (mean power), not MWh / kW
PRICE_EUR = {"price_Measure_Unit.name": {"MWH"}, "currency_Unit.name": {"EUR"}}


def declared_units(xml_bytes):
    """{unit tag: set of values} declared in a document (one entry per TimeSeries)."""
    out = {}
    if not xml_bytes:
        return out
    for x in ET.fromstring(xml_bytes).iter():
        name = local(x.tag)
        if name in UNIT_TAGS and x.text:
            out.setdefault(name, set()).add(x.text.strip())
    return out


def check_units(xml_bytes, expect, what=""):
    """Raise ValueError if the document declares a unit outside `expect` ({tag: allowed set}). A tag the document
    does not declare is not an error (older documents)."""
    for tag, got in declared_units(xml_bytes).items():
        ok = expect.get(tag)
        if ok is not None and not got <= ok:
            raise ValueError(f"unexpected unit {tag}={sorted(got)} (expected {sorted(ok)}) {what}")


def parse_series(xml_bytes, complete_hours=False, full_period=False) -> pd.Series:
    """Hourly means of an A65-style document. complete_hours=True drops hours with fewer points than the resolution
    implies (e.g. 1 of 4 quarters): the newest hour of a fetch can be incomplete and was stored 3-4x too high for
    SE_1 / SE_2 load on 3 Dec 2026 (data-quality job). Default False keeps the old output.
    full_period=True: see period_points (A03 curves published for the whole period, e.g. A61 capacities)."""
    if not xml_bytes:
        return pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
    root = ET.fromstring(xml_bytes)
    vals = {}
    for ts in children(root, "TimeSeries"):
        for per in children(ts, "Period"):                         # PT15M / PT30M / PT60M
            for t, v in period_points(ts, per, full_period=full_period):
                vals[t] = v
    s = pd.Series(vals, dtype=float).sort_index()
    if not len(s):
        return s
    if complete_hours:
        step_min = int(s.index.to_series().diff().min().total_seconds() // 60) if len(s) > 1 else 60
        need = max(1, 60 // max(step_min, 1))
        n = s.resample("1h").count()
        return s.resample("1h").mean()[n >= need]
    return s.resample("1h").mean()
