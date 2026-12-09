#!/usr/bin/env python3
"""Balancing data from the ENTSO-E Transparency Platform (thread "Build CH balancing and fundamentals forecasts",
user 9 Dec 2026: forecast CH NRV, FCR / aFRR / mFRR capacity and energy prices).

Kinds (controlArea / area = the zone's EIC; native resolution kept, timestamps = interval start, UTC):
    imb_price     A85                       imbalance prices (CH: single price since 1 Jan 2026)
    imb_volume    A86                       total imbalance volume (NRV)
    act_price     A84, processType A16      prices of activated balancing energy (FCR/aFRR/mFRR/RR, up/down)
    act_price_mfrr_sa / _da  A84, processType A60 / A61   mFRR scheduled / direct activation prices (CH mFRR is here)
    (A83 activated volumes are not served by the API: 400 "not allowed", 9 Dec 2026 -> CH volumes come from the
     Swissgrid control-energy file, collect_swissgrid_balance.py)
    cap_fcr       A81 / B95, A52, daily     contracted FCR: amount (MW) and price
    cap_afrr      A81 / B95, A51, daily     contracted aFRR
    cap_mfrr      A81 / B95, A47, daily     contracted mFRR
Columns are built from what each TimeSeries declares, so schema changes add columns instead of breaking:
    <processType>_<businessType>_<flowDirection>[_<marketAgreement>]_<field>[_<category>]_<unit or currency>
e.g. act_price "A16_A96_A01_activation_Price.amount_EUR" = aFRR up price. Prices keep their currency (CH capacity
prices are CHF); quantities must be MW (MAW) or MWh (MWH) — anything else (kW ...) stops the kind (user rule 4 Dec 2026).

Writes data/entsoe/balancing/<kind>_<zone>_<year>.csv.gz (newer fetch wins per cell; TSOs revise up to ~2 weeks).
    python collect_entsoe_balancing.py                         # daily: last 21 days .. D+2, all kinds, CH
    python collect_entsoe_balancing.py --first-year 2017       # backfill (stored past years skipped unless --force)
    python collect_entsoe_balancing.py --zones CH,AT,FR --kinds cap_fcr,cap_afrr
    python collect_entsoe_balancing.py --dry-run               # fetch 3 days, print shapes, write nothing
Windows that fail are split (month -> 8 days -> 1 day); a day that still fails is reported (red run).
Licence: ENTSO-E Transparency; balancing items not yet confirmed on the free re-use list -> research only
(claude/data-licences.md). Logs: counts, dates, column names only."""
import argparse
import gzip
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import xml.etree.ElementTree as ET

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import entsoe_api as E  # noqa: E402

UTC = timezone.utc
ZH = ZoneInfo("Europe/Zurich")
DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "entsoe" / "balancing"
EIC = {"CH": "10YCH-SWISSGRIDZ", "AT": "10YAT-APG------L", "FR": "10YFR-RTE------C",
       "DE_LU": "10Y1001A1001A82H", "DE": "10Y1001A1001A83F"}
KINDS = {
    "imb_price": ({"documentType": "A85"}, "controlArea_Domain"),
    "imb_volume": ({"documentType": "A86"}, "controlArea_Domain"),
    "act_price": ({"documentType": "A84", "processType": "A16"}, "controlArea_Domain"),
    "act_price_mfrr_sa": ({"documentType": "A84", "processType": "A60"}, "controlArea_Domain"),
    "act_price_mfrr_da": ({"documentType": "A84", "processType": "A61"}, "controlArea_Domain"),
    "cap_fcr": ({"documentType": "A81", "businessType": "B95", "processType": "A52",
                 "Type_MarketAgreement.Type": "A01"}, "controlArea_Domain"),
    "cap_afrr": ({"documentType": "A81", "businessType": "B95", "processType": "A51",
                  "Type_MarketAgreement.Type": "A01"}, "controlArea_Domain"),
    "cap_mfrr": ({"documentType": "A81", "businessType": "B95", "processType": "A47",
                  "Type_MarketAgreement.Type": "A01"}, "controlArea_Domain"),
}
QTY_OK = {"MAW", "MWH"}
SKIP_POINT = {"position"}
FAILED = []


def ymdhm(t):
    return t.strftime("%Y%m%d%H%M")


def _text(ts, name):
    x = E.find(ts, name)
    return x.text.strip() if x is not None and x.text else ""


def _step(res):
    if res.startswith("PT") and res.endswith("M"):
        return pd.Timedelta(minutes=int(res[2:-1]))
    if res.startswith("PT") and res.endswith("H"):
        return pd.Timedelta(hours=int(res[2:-1]))
    if res == "P1D":
        return pd.Timedelta(days=1)
    if res == "P7D":
        return pd.Timedelta(days=7)
    raise ValueError(f"resolution {res}")


def parse(raw, kind):
    """{column: {ts: value}} from one document (or a list of documents)."""
    out = {}
    docs = raw if isinstance(raw, list) else [raw]
    for doc in docs:
        if not doc:
            continue
        root = ET.fromstring(doc)
        doc_pt = _text(root, "process.processType")
        for ts in E.children(root, "TimeSeries"):
            qunit = _text(ts, "quantity_Measure_Unit.name")
            if qunit and qunit not in QTY_OK:
                raise ValueError(f"{kind}: unexpected quantity unit {qunit}")
            cur = _text(ts, "currency_Unit.name")
            key = "_".join(x for x in (doc_pt or "", _text(ts, "businessType"), _text(ts, "flowDirection.direction"),
                                       _text(ts, "type_MarketAgreement.type")) if x)
            for per in E.children(ts, "Period"):
                start = pd.Timestamp(E.find(per, "start").text)
                step = _step(E.find(per, "resolution").text)
                for p in E.children(per, "Point"):
                    pos = int(E.find(p, "position").text)
                    t = start + (pos - 1) * step
                    cats, nums = [], {}
                    for leaf in p.iter():
                        name = E.local(leaf.tag)
                        if leaf is p or name in SKIP_POINT or len(leaf) or not leaf.text:
                            continue
                        v = leaf.text.strip()
                        try:
                            nums[name] = float(v)
                        except ValueError:
                            cats.append(v)
                    for name, v in nums.items():
                        unit = cur if ("rice" in name or "amount" in name.lower()) else qunit
                        col = "_".join(x for x in (key, name, "_".join(cats), unit) if x)
                        out.setdefault(col, {})[t] = v
    return out


def fetch(token, kind, zone, t0, t1):
    params, dom = KINDS[kind]
    p = dict(params, periodStart=ymdhm(t0), periodEnd=ymdhm(t1))
    p[dom] = EIC[zone]
    return parse(E.fetch(token, p), kind)


def merge(acc, part):
    for c, d in part.items():
        acc.setdefault(c, {}).update(d)


def window(token, kind, zone, t0, t1, sizes=(31, 8, 1)):
    """Fetch [t0, t1) in chunks of sizes[0] days; a failing chunk is retried with the next smaller size."""
    got, s = {}, t0
    while s < t1:
        e = min(t1, s + timedelta(days=sizes[0]))
        try:
            merge(got, fetch(token, kind, zone, s, e))
        except ValueError:
            raise
        except Exception as ex:
            if len(sizes) > 1:
                merge(got, window(token, kind, zone, s, e, sizes[1:]))
            else:
                print(f"  FAILED {kind} {zone} {s:%Y-%m-%d}: {str(ex)[:120]}", flush=True)
                FAILED.append(f"{kind} {zone} {s:%Y-%m-%d}")
        s = e
    return got


def frame(data):
    df = pd.DataFrame({c: pd.Series(d, dtype=float) for c, d in data.items()}).sort_index()
    df.index.name = "ts_utc"
    return df


def store(kind, zone, df):
    for y, part in df.groupby(df.index.year):
        f = OUT / f"{kind}_{zone}_{y}.csv.gz"
        if f.exists():
            prev = pd.read_csv(f, index_col="ts_utc", parse_dates=["ts_utc"])
            part = part.combine_first(prev)
        part = part.reindex(sorted(part.columns), axis=1)
        with gzip.open(f, "wt") as fh:
            part.to_csv(fh, float_format="%.4g")
        print(f"{kind} {zone} {y}: {len(part)} rows x {part.shape[1]} cols, "
              f"{part.index.min():%m-%d %H:%M}..{part.index.max():%m-%d %H:%M}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--first-year", type=int)
    ap.add_argument("--last-year", type=int, help="backfill up to this year only (chunked backfills under the job timeout)")
    ap.add_argument("--zones", default="CH")
    ap.add_argument("--kinds", default=",".join(KINDS))
    ap.add_argument("--days", type=int, default=21, help="daily mode: days back")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    token = os.environ.get("ENTSOE_TOKEN")
    if not token:
        print("SKIPPED: set the ENTSOE_TOKEN secret"); return 0
    now = datetime.now(UTC)
    today = now.astimezone(ZH).date()
    end = datetime.combine(today + timedelta(days=2), datetime.min.time(), ZH).astimezone(UTC)
    if not args.dry_run:
        OUT.mkdir(parents=True, exist_ok=True)
    for zone in args.zones.split(","):
        for kind in args.kinds.split(","):
            t = time.time()
            try:
                if args.dry_run:
                    df = frame(window(token, kind, zone, end - timedelta(days=4), end))
                    print(f"DRY {kind} {zone}: {df.shape}, "
                          f"{df.index.min() if len(df) else '-'}..{df.index.max() if len(df) else '-'}, "
                          f"steps {df.index.to_series().diff().value_counts().head(2).to_dict() if len(df) else {}}",
                          flush=True)
                    for c in df.columns:
                        print(f"    {c}: {int(df[c].notna().sum())} values", flush=True)
                    continue
                if args.first_year:
                    for y in range(args.first_year, (args.last_year or now.year) + 1):
                        f = OUT / f"{kind}_{zone}_{y}.csv.gz"
                        if f.exists() and y < now.year and not args.force:
                            continue
                        t0 = datetime(y, 1, 1, tzinfo=UTC) - timedelta(hours=1)
                        t1 = min(datetime(y + 1, 1, 1, tzinfo=UTC) - timedelta(hours=1), end)
                        df = frame(window(token, kind, zone, t0, t1))
                        if len(df):
                            store(kind, zone, df)
                        else:
                            print(f"{kind} {zone} {y}: no data", flush=True)
                else:
                    df = frame(window(token, kind, zone, end - timedelta(days=args.days + 2), end, sizes=(8, 1)))
                    if len(df):
                        store(kind, zone, df)
                    else:
                        print(f"{kind} {zone}: no data in window", flush=True)
            except ValueError as ex:                       # unit or format problem: stop this kind, keep others
                print(f"  FAILED {kind} {zone}: {str(ex)[:160]}", flush=True)
                FAILED.append(f"{kind} {zone} format")
            print(f"{kind} {zone} done in {time.time() - t:.0f}s", flush=True)
    if FAILED:
        print(f"::error::{len(FAILED)} windows failed: {FAILED[:20]}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
