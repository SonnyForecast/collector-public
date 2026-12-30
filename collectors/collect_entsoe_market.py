#!/usr/bin/env python3
"""ENTSO-E market data: outages, cross-border flows, day-ahead NTC.

  outages   Unavailability of generation units (A80) and production units (A77) in CH, FR, DE_LU, IT_NORTH.
            One row per (document mRID, revision, unit, available-capacity block):
            created_utc (publication time of that revision: use only rows created before the issue time),
            status (A05 active, A09 cancelled, A13 withdrawn), business_type (A53 planned, A54 forced),
            unit_eic, unit_name, psr (production type, B14 = nuclear), nominal_mw, start_utc, end_utc, available_mw.
            The API returns the latest revision of each outage only; every run adds the revisions published since
            the last run, so from now on all revisions are kept (point-in-time archive). For the history a backtest
            must drop outages whose (latest) revision was created after the issue time.
            -> data/entsoe/outages_<zone>.csv.gz
  outages --since-update N   (added 1 Dec 2026) Only the outage documents updated in the
            last N days (API filters PeriodStartUpdate / PeriodEndUpdate), event window one year back to two years
            ahead. Cheap enough for zones with many documents (DE_LU, IT_NORTH) and AT; run daily it builds the same
            point-in-time archive as CH / FR (every revision with its created_utc) from now on. Zones outside
            OUTAGE_ZONES are written to data/entsoe/outages_live_<zone>.csv.gz (history before: outages_<zone>_<year>).
  revisions Older revisions of the outages that matter for a backtest (the plain query returns only the latest one;
            "Older versions of an outage is returned only when mRID parameter is used", ENTSO-E API guide): outages
            with more than one revision whose latest revision was published after they started, lasting >= 1 day,
            >= 300 MW, ending after June 2024. One request per outage; resumable (outages whose revisions are all in
            the archive are skipped), stops after REV_MAX_MIN minutes (default 100) so the run can commit.
  flows     Physical flows (A11), hourly MW, CH <-> DE_LU, FR, IT_NORTH, AT (both directions); realised values,
            usable with a lag (published about an hour after real time) -> data/entsoe/flows_ch_<year>.csv
  ntc       Day-ahead forecasted transfer capacities (A61, contract A01), same borders; check the publication time
            against the 07:00 / 10:00 issue before using them -> data/entsoe/ntc_ch_<year>.csv

Past years are fetched once; the current year (outages: last 120 days and the year ahead) every run.

    python collect_entsoe_market.py                    # everything, 2023 .. now
    python collect_entsoe_market.py outages flows      # some parts
    python collect_entsoe_market.py --first-year 2024
    python collect_entsoe_market.py flows ntc --first-year 2015 --force   # re-fetch stored past years (gap repair)
    python collect_entsoe_market.py outages --zone FR --backfill-from 2015   # history before the archive
    python collect_entsoe_market.py outages --by-year --zone DE_LU --backfill-from 2015 [--to-year 2026] [--max-min 330]
    python collect_entsoe_market.py outages --zone FR   # one zone
    python collect_entsoe_market.py flows ntc --border-hub ES --first-year 2021   # ES-FR and ES-PT borders
    python collect_entsoe_market.py outages --zone DE_LU,IT_NORTH,AT --since-update 3   # daily archive, big zones
    python collect_entsoe_market.py outages --by-year --zone AT --backfill-from 2019 --split-pages   # complete windows
"""
import os
import sys
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

import entsoe_api
from entsoe_api import EIC, children, find, local

import os as _os
# Data folder: the checked-out private data repo (env DATA_ROOT); default = next to this script
DATA_HOME = Path(_os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))

OUT = DATA_HOME / "data" / "entsoe"
FIRST_YEAR = 2023
OUTAGE_ZONES = ["CH", "FR"]               # DE_LU, IT_NORTH: too many documents for this approach (later, filtered)
OUTAGE_DOCS = {"A80": "generation_unit", "A77": "production_unit"}
BORDERS = ["DE_LU", "FR", "IT_NORTH", "AT"]
# --border-hub ZONE (30 Dec 2026): flows / ntc of another zone's borders -> <kind>_<zone>_<year>.csv; default CH unchanged
BORDER_HUBS = {"CH": BORDERS, "ES": ["FR", "PT"]}
PAGE = 200                     # documents per answer; the API accepts offsets up to 4800
# Opt-in (--split-pages, 2 Dec 2026): split a window whose first answer is a full page instead of paging with offset.
# Multi-page answers lose and repeat documents (paging order not stable): supply-margin probes 5 / 6, IT_NORTH A80
# 2026 one year-long query 4583 documents, but 25-30 Nov alone 185 and May-June 457 (per-year file: 34 / 56); windows
# of up to 5 days (one or two pages) agree exactly; the update-filter (live) query is complete. Default unchanged.
SPLIT_PAGES = False
MIN_SPLIT = timedelta(hours=6)  # below this, page with offset as before
UTC = timezone.utc


def ymdhm(t):
    return t.strftime("%Y%m%d%H%M")


# ---------------------------------------------------------------- outages
def parse_outage(xml_bytes, zone, doc):
    root = ET.fromstring(xml_bytes)
    head = {local(x.tag): x.text for x in root if len(x) == 0}
    st = find(root, "docStatus")
    status = find(st, "value").text if st is not None else "A05"
    rows = []
    for ts in children(root, "TimeSeries"):
        g = {local(x.tag): x.text for x in ts.iter() if len(x) == 0 and x.text and x.text.strip()}
        nominal = next((v for k, v in g.items() if k.endswith("nominalP")), None)
        for per in [x for x in ts.iter() if local(x.tag) == "Available_Period"]:
            p0 = pd.Timestamp(find(per, "start").text); p1 = pd.Timestamp(find(per, "end").text)
            res = pd.Timedelta(find(per, "resolution").text)        # ISO 8601: PT1M, PT60M, P1D
            pts = sorted((int(find(p, "position").text), float(find(p, "quantity").text))
                         for p in children(per, "Point"))
            for k, (pos, q) in enumerate(pts):      # curve type A03: a point holds until the next one
                s = p0 + (pos - 1) * res
                e = p0 + (pts[k + 1][0] - 1) * res if k + 1 < len(pts) else p1
                rows.append(dict(zone=zone, doc=doc, mrid=head.get("mRID"), revision=int(head.get("revisionNumber", 1)),
                                 created_utc=head.get("createdDateTime"), status=status,
                                 business_type=g.get("businessType"),
                                 unit_eic=g.get("production_RegisteredResource.mRID") or g.get("mRID"),
                                 unit_name=g.get("production_RegisteredResource.name") or g.get("name"),
                                 psr=next((v for k, v in g.items() if k.endswith("psrType")), None), nominal_mw=float(nominal) if nominal else None,
                                 start_utc=s, end_utc=min(e, p1), available_mw=q))
    return rows


def resource_fields(ts):
    """Names inside production_RegisteredResource are not unique (mRID, name): read them explicitly."""
    out = {}
    for x in ts:
        if local(x.tag) == "production_RegisteredResource":
            for y in x:
                if local(y.tag) in ("mRID", "name"):
                    out[f"production_RegisteredResource.{local(y.tag)}"] = y.text
    return out


def outage_window(token, zone, doc, t0, t1, depth=0, eic=None, max_depth=3, upd=None):
    rows, offset = [], 0
    while True:
        params = {"documentType": doc, "BiddingZone_Domain": eic or EIC[zone], "periodStart": ymdhm(t0),
                  "periodEnd": ymdhm(t1), "offset": offset}
        if upd:                                           # only documents updated in [upd[0], upd[1])
            params.update(PeriodStartUpdate=ymdhm(upd[0]), PeriodEndUpdate=ymdhm(upd[1]))
        docs = entsoe_api.fetch(token, params)
        if not docs:
            break
        if not isinstance(docs, list):
            docs = [docs]
        if SPLIT_PAGES and offset == 0 and len(docs) >= PAGE and t1 - t0 > MIN_SPLIT:
            mid = t0 + (t1 - t0) / 2
            time.sleep(0.3)
            return (outage_window(token, zone, doc, t0, mid, depth, eic, max_depth, upd)
                    + outage_window(token, zone, doc, mid, t1, depth, eic, max_depth, upd))
        for d in docs:
            r = parse_outage_full(d, zone, OUTAGE_DOCS[doc])
            rows += r
        if len(docs) < PAGE:
            break
        offset += PAGE
        if offset % 1000 == 0:
            print(f"    {zone} {doc} {t0:%Y-%m-%d}: {offset} documents so far", flush=True)
        if offset > 4800:                     # too many documents: split the window
            if depth > max_depth or t1 - t0 < timedelta(days=2):
                print(f"  WARNING {zone} {doc} {t0:%Y-%m-%d}: more than 5000 documents, some missing", flush=True)
                break
            mid = t0 + (t1 - t0) / 2
            return (outage_window(token, zone, doc, t0, mid, depth + 1, eic, max_depth, upd)
                    + outage_window(token, zone, doc, mid, t1, depth + 1, eic, max_depth, upd))
        time.sleep(0.5)
    return rows


def parse_outage_full(xml_bytes, zone, doc):
    rows = parse_outage(xml_bytes, zone, doc)
    if rows:
        root = ET.fromstring(xml_bytes)
        ts = children(root, "TimeSeries")
        if ts:
            rf = resource_fields(ts[0])
            for r in rows:
                r["unit_eic"] = rf.get("production_RegisteredResource.mRID", r["unit_eic"])
                r["unit_name"] = rf.get("production_RegisteredResource.name", r["unit_name"])
    return rows


KEY = ["mrid", "revision", "unit_eic", "start_utc", "available_mw"]


def outages(token, first_year, full=False, zones=None, backfill_from=None, since_update=None):
    """backfill_from: fetch outages from that year up to FIRST_YEAR (the start of the stored archive) and merge them
    in (history backfill; the latest revision of each outage only, as for every pre-archive period).
    since_update: only documents updated in the last N days (see the module doc)."""
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    for zone in zones or OUTAGE_ZONES:
        live = since_update and zone not in OUTAGE_ZONES
        f = OUT / (f"outages_live_{zone}.csv.gz" if live else f"outages_{zone}.csv.gz")
        old = pd.read_csv(f) if f.exists() and not full else None
        upd = (now - timedelta(days=since_update), now + timedelta(hours=1)) if since_update else None
        if old is not None and not upd and old.psr.isna().all():      # written before the psrType fix: fetch the history again
            print(f"outages {zone}: no production types in the archive, refetching from {first_year}", flush=True)
            old = None
        start = datetime(first_year, 1, 1, tzinfo=UTC) if old is None else now - timedelta(days=120)
        end = now + timedelta(days=366)
        if upd:
            start, end = now - timedelta(days=365), now + timedelta(days=730)
        if backfill_from and old is not None:
            start, end = datetime(backfill_from, 1, 1, tzinfo=UTC), datetime(FIRST_YEAR, 1, 1, tzinfo=UTC)
        rows, t0 = [], start
        while t0 < end:                       # windows up to a year (API limit); split when > 5000 documents
            t1 = min(end, t0 + timedelta(days=365))
            for doc in OUTAGE_DOCS:
                try:
                    tw = time.time(); n0 = len(rows)
                    rows += outage_window(token, zone, doc, t0, t1, upd=upd)
                    print(f"  {zone} {doc} {t0:%Y-%m-%d}..{t1:%Y-%m-%d}: {len(rows) - n0} rows, {time.time() - tw:.0f} s", flush=True)
                except Exception as e:
                    print("  FAILED outages", zone, doc, t0.date(), e, flush=True)
                time.sleep(0.5)
            t0 = t1
        new = pd.DataFrame(rows)
        if new.empty and old is None:
            print("outages", zone, "nothing returned"); continue
        if len(new):
            new["start_utc"] = pd.to_datetime(new.start_utc, utc=True).dt.strftime("%Y-%m-%d %H:%M")
            new["end_utc"] = pd.to_datetime(new.end_utc, utc=True).dt.strftime("%Y-%m-%d %H:%M")
        df = new if old is None else pd.concat([old, new], ignore_index=True)
        df = df.drop_duplicates(KEY, keep="last").sort_values(["created_utc", "mrid", "revision", "start_utc"])
        df.to_csv(f, index=False, compression={"method": "gzip", "compresslevel": 9, "mtime": 0})
        multi = df.groupby("mrid").revision.nunique().gt(1).sum()
        print(f"outages {zone}: {len(df)} rows, {df.mrid.nunique()} outages, {multi} with >1 revision kept, "
              f"nuclear rows {int((df.psr == 'B14').sum())}, created {df.created_utc.min()} .. {df.created_utc.max()}",
              flush=True)


DE_AT_LU = "10Y1001A1001A63L"
SPLIT = datetime(2018, 9, 30, 22, tzinfo=UTC)          # DE-LU / AT split, delivery 1 Oct 2018 00:00 CET


CHUNK_MONTHS = 0   # --chunk-months N (9 Dec 2026): request N-month windows instead of one year (DE_LU: ENTSO-E 527
TRIES = 1          # interruptions after ~1 h); --tries N: retry a failed window (2 and 6 min pauses). Rows are the same:
                   # an outage in two windows is returned twice and dropped by the KEY de-duplication below.


def chunks(t0, t1, months):
    if not months:
        yield t0, t1; return
    a = t0
    while a < t1:
        m = a.month - 1 + months
        b = min(datetime(a.year + m // 12, m % 12 + 1, 1, tzinfo=UTC), t1)
        yield a, b
        a = b


def store_outages(new, f):
    new = new.copy()
    new["start_utc"] = pd.to_datetime(new.start_utc, utc=True).dt.strftime("%Y-%m-%d %H:%M")
    new["end_utc"] = pd.to_datetime(new.end_utc, utc=True).dt.strftime("%Y-%m-%d %H:%M")
    new = new.drop_duplicates(KEY, keep="last").sort_values(["created_utc", "mrid", "revision", "start_utc"])
    new.to_csv(f, index=False, compression={"method": "gzip", "compresslevel": 9, "mtime": 0})
    return new


PART_MONTHS = 3   # --part-months N: length of a --part (3 = quarters; 1 = months for the heavy DE-AT-LU years)


def quarter_bounds(y, q, now, months=None):
    m = months or PART_MONTHS
    a = datetime(y, m * (q - 1) + 1, 1, tzinfo=UTC)
    b = datetime(y + 1, 1, 1, tzinfo=UTC) if m * q >= 12 else datetime(y, m * q + 1, 1, tzinfo=UTC)
    return a, min(b, now)


def merge_outage_parts(zone, y, parts_dir):
    """--merge-parts DIR (10 Dec 2026): build outages_<zone>_<y>.csv.gz from the quarter files written by --part
    (one job per quarter fits the 6-h job limit; a German year takes 5-10 h). Stored only if every quarter that has
    started is there; the result is the same as one year-long fetch (same KEY de-duplication)."""
    now = datetime.now(UTC)
    need = [q for q in range(1, 12 // PART_MONTHS + 1) if quarter_bounds(y, q, now)[0] < now]
    files = [Path(parts_dir) / f"outages_{zone}_{y}_q{q}.csv.gz" for q in need]
    missing = [str(q) for q, f in zip(need, files) if not f.exists()]
    if missing:
        print(f"outages {zone} {y}: quarter(s) {','.join(missing)} missing, NOT stored (failures or no rows), rerun",
              flush=True); return
    new = store_outages(pd.concat([pd.read_csv(f) for f in files], ignore_index=True), OUT / f"outages_{zone}_{y}.csv.gz")
    print(f"outages {zone} {y}: {len(new)} rows, {new.mrid.nunique()} outages, stored", flush=True)


def outages_by_year(token, zone, y0, y1, max_min=330, force=False, part=None, parts_dir=None):
    """History backfill for zones with many documents (DE_LU, IT_NORTH): one file per year,
    outages_<zone>_<year>.csv.gz = every outage overlapping that calendar year (UTC), latest revision only. An outage
    spanning two years appears in both files: deduplicate on (mrid, revision, start_utc) when reading. A past year is
    stored only when every request succeeded, so a stored year is skipped on reruns; the current year is rewritten.
    DE_LU before the split (Oct 2018) = the joint DE-AT-LU zone (Austrian units included; `zone` 'DE_AT_LU').
    Not part of the daily archive (OUTAGE_ZONES). Workflow outages_history.yml runs one job per zone and year."""
    t_start = time.time()
    now = datetime.now(UTC)
    for y in range(y0, y1 + 1):
        f = OUT / f"outages_{zone}_{y}.csv.gz"
        if f.exists() and y < now.year and not force:   # --force: re-fetch a stored year (e.g. with --split-pages)
            print(f"outages {zone} {y}: stored, skipped", flush=True); continue
        if (time.time() - t_start) / 60 > max_min:
            print("time budget reached before", y, flush=True); break
        a, b = datetime(y, 1, 1, tzinfo=UTC), min(datetime(y + 1, 1, 1, tzinfo=UTC), now)
        spans = [(zone, None, a, b)]
        if zone == "DE_LU" and a < SPLIT:
            spans = [("DE_AT_LU", DE_AT_LU, a, min(b, SPLIT))] + ([(zone, None, SPLIT, b)] if b > SPLIT else [])
        if part:                                       # --part Q: only quarter Q, written to parts_dir
            qa, qb = quarter_bounds(y, part, now)
            spans = [(z_, e_, max(s0, qa), min(s1, qb)) for z_, e_, s0, s1 in spans if s0 < qb and s1 > qa]
        rows, ok = [], True
        for zname, eic, s0, s1 in spans:
            for doc in OUTAGE_DOCS:
                for t0, t1 in chunks(s0, s1, CHUNK_MONTHS):
                    for attempt in range(1, TRIES + 1):   # TRIES=1, CHUNK_MONTHS=0: one year-long request, as before
                        try:
                            tw = time.time(); n0 = len(rows)
                            r = outage_window(token, zone, doc, t0, t1, eic=eic, max_depth=6)
                            for x in r:
                                x["zone"] = zname
                            rows += r
                            print(f"  {zname} {doc} {t0:%Y-%m-%d}..{t1:%Y-%m-%d}: {len(rows) - n0} rows, "
                                  f"{time.time() - tw:.0f} s", flush=True)
                            break
                        except Exception as e:
                            print(f"  FAILED outages {zname} {doc} {t0.date()} try {attempt}/{TRIES}: {str(e)[:120]}",
                                  flush=True)
                            if attempt == TRIES:
                                ok = False
                            else:
                                time.sleep(120 * attempt)
        new = pd.DataFrame(rows)
        if part:
            f = Path(parts_dir) / f"outages_{zone}_{y}_q{part}.csv.gz"
            f.parent.mkdir(parents=True, exist_ok=True)
        if ok and len(new):
            new = store_outages(new, f)
        print(f"outages {zone} {y}{f' q{part}' if part else ''}: {len(new)} rows, "
              f"{new.mrid.nunique() if len(new) else 0} outages, "
              f"{'stored' if ok and len(new) else 'NOT stored (failures or no rows), rerun'}", flush=True)


def revisions(token, zones=None, max_min=None):
    max_min = float(os.environ.get("REV_MAX_MIN", 100)) if max_min is None else max_min
    t0 = time.time()
    for zone in zones or OUTAGE_ZONES:
        f = OUT / f"outages_{zone}.csv.gz"
        if not f.exists():
            continue
        o = pd.read_csv(f)
        c = pd.to_datetime(o.created_utc, utc=True); st = pd.to_datetime(o.start_utc, utc=True)
        en = pd.to_datetime(o.end_utc, utc=True)
        g = pd.DataFrame({"mrid": o.mrid, "doc": o.doc, "rev": o.revision, "created": c, "start": st, "end": en,
                          "nom": o.nominal_mw}).groupby("mrid").agg(
            doc=("doc", "first"), rev=("rev", "max"), nrev=("rev", "nunique"), created=("created", "max"),
            start=("start", "min"), end=("end", "max"), nom=("nom", "max"))
        g["dur"] = (g.end - g.start).dt.total_seconds() / 86400
        todo = g[(g.rev > 1) & (g.nrev < g.rev) & (g.created > g.start) & (g.dur >= 1) &
                 (g.end > pd.Timestamp("2024-06-01", tz="UTC")) & (g.nom >= 300)]
        print(f"revisions {zone}: {len(todo)} outages to complete", flush=True)
        doc_code = {v: k for k, v in OUTAGE_DOCS.items()}
        rows, done = [], 0
        for mrid, r in todo.iterrows():
            if time.time() - t0 > max_min * 60:
                print(f"  time limit of {max_min} min reached; the rest next run", flush=True); break
            p0 = r.start - timedelta(days=1)
            p1 = min(r.end + timedelta(days=1), p0 + timedelta(days=365))
            params = {"documentType": doc_code[r.doc], "BiddingZone_Domain": EIC[zone], "mRID": mrid,
                      "periodStart": ymdhm(p0), "periodEnd": ymdhm(p1)}
            try:
                off = 0
                while True:
                    docs = entsoe_api.fetch(token, dict(params, offset=off))
                    if not docs:
                        break
                    docs = docs if isinstance(docs, list) else [docs]
                    for d in docs:
                        rows += parse_outage_full(d, zone, r.doc)
                    if len(docs) < PAGE:
                        break
                    off += PAGE
            except Exception as e:
                print("  FAILED", zone, mrid, e, flush=True)
            done += 1
            if done % 100 == 0:
                print(f"  {zone}: {done}/{len(todo)} outages, {len(rows)} rows, {time.time() - t0:.0f} s", flush=True)
            time.sleep(0.3)
        if rows:
            new = pd.DataFrame(rows)
            new["start_utc"] = pd.to_datetime(new.start_utc, utc=True).dt.strftime("%Y-%m-%d %H:%M")
            new["end_utc"] = pd.to_datetime(new.end_utc, utc=True).dt.strftime("%Y-%m-%d %H:%M")
            df = pd.concat([o, new], ignore_index=True).drop_duplicates(KEY, keep="last")
            df = df.sort_values(["created_utc", "mrid", "revision", "start_utc"])
            df.to_csv(f, index=False, compression={"method": "gzip", "compresslevel": 9, "mtime": 0})
            print(f"revisions {zone}: +{len(df) - len(o)} rows from {done} outages; "
                  f"{int(df.groupby('mrid').revision.nunique().gt(1).sum())} outages with >1 revision", flush=True)
        if time.time() - t0 > max_min * 60:
            break


# ---------------------------------------------------------------- flows and NTC
# Before the DE-AT-LU split (delivery 1 Oct 2018) the German side is not the DE_LU zone: physical flows are reported
# for the German country area, the day-ahead NTC for the joint DE-AT-LU zone (1 Dec 2026: the stored 2015 - Sep 2018
# DE columns were empty, and readers that fill NaN with 0 saw zero flow).
SPLIT = datetime(2018, 10, 1, tzinfo=UTC)
PRE_SPLIT_DE = {"flows": "10Y1001A1001A83F", "ntc": "10Y1001A1001A63L"}
FAILED_WINDOWS = []


def _domain(kind, zone, t0):
    return PRE_SPLIT_DE[kind] if zone == "DE_LU" and t0 < SPLIT else EIC[zone]


def _fetch_border(token, kind, a, b, t0, t1):
    p = {"in_Domain": _domain(kind, b, t0), "out_Domain": _domain(kind, a, t0),
         "periodStart": ymdhm(t0), "periodEnd": ymdhm(t1)}
    p.update({"documentType": "A11"} if kind == "flows" else
             {"documentType": "A61", "contract_MarketAgreement.Type": "A01"})
    return entsoe_api.parse_series(entsoe_api.fetch(token, p), full_period=(kind == "ntc"))   # A61: whole day published


def border_series(token, kind, a, b, y0, y1):
    """kind: flows (A11) or ntc (A61 day-ahead). From a to b, quarterly requests; a failed quarter is retried month by
    month, and a month that still fails is reported (the run ends red instead of storing a silent gap)."""
    parts, t0 = [], y0
    while t0 < y1:
        t1 = min(y1, (t0.replace(day=1) + timedelta(days=95)).replace(day=1))
        if t0 < SPLIT < t1:
            t1 = SPLIT
        try:
            parts.append(_fetch_border(token, kind, a, b, t0, t1))
        except Exception as e:
            print(f"  retry by month {kind} {a}>{b} {t0.date()}: {str(e)[:120]}", flush=True)
            m0 = t0
            while m0 < t1:
                m1 = min(t1, (m0.replace(day=1) + timedelta(days=32)).replace(day=1))
                try:
                    parts.append(_fetch_border(token, kind, a, b, m0, m1))
                except Exception as e2:
                    print(f"  FAILED {kind} {a}>{b} {m0.date()}: {str(e2)[:120]}", flush=True)
                    FAILED_WINDOWS.append(f"{kind} {a}>{b} {m0:%Y-%m}")
                time.sleep(0.5); m0 = m1
        time.sleep(0.5); t0 = t1
    parts = [x for x in parts if len(x)]
    s = pd.concat(parts).sort_index() if parts else pd.Series(dtype=float)
    return s[~s.index.duplicated(keep="last")]


def borders(token, kind, first_year, force=False, hub="CH"):
    this = date.today().year
    for y in range(first_year, this + 1):
        f = OUT / f"{kind}_{hub.lower()}_{y}.csv"
        if f.exists() and y < this and not force:   # past years once (minutes are limited); --force repairs gaps
            continue
        y0 = datetime(y, 1, 1, tzinfo=UTC)
        y1 = min(datetime(y + 1, 1, 1, tzinfo=UTC), datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
                 + timedelta(days=2))
        cols = {}
        for nb in BORDER_HUBS[hub]:
            for a, b in ((hub, nb), (nb, hub)):
                cols[f"{a}>{b}"] = border_series(token, kind, a, b, y0, y1)
        df = pd.DataFrame(cols)
        if f.exists():
            prev = pd.read_csv(f, index_col="ts_utc", parse_dates=["ts_utc"])
            df = df.combine_first(prev) if len(df) else prev
        if len(df):
            df.index.name = "ts_utc"
            df.round(1).to_csv(f)
        print(kind, y, len(df), "hours,", df.notna().sum().to_dict(), flush=True)


def main(argv):
    token = os.environ.get("ENTSOE_TOKEN")
    if not token:
        print("SKIPPED: set the ENTSOE_TOKEN secret"); return 0
    first = int(argv[argv.index("--first-year") + 1]) if "--first-year" in argv else FIRST_YEAR
    parts = [a for a in argv if a in ("outages", "revisions", "flows", "ntc")] or ["flows", "ntc", "outages", "revisions"]
    OUT.mkdir(parents=True, exist_ok=True)
    for p in parts:
        t = time.time()
        zones = argv[argv.index("--zone") + 1].split(",") if "--zone" in argv else None
        if p == "outages":
            global SPLIT_PAGES, CHUNK_MONTHS, TRIES
            SPLIT_PAGES = "--split-pages" in argv
            CHUNK_MONTHS = int(argv[argv.index("--chunk-months") + 1]) if "--chunk-months" in argv else 0
            TRIES = int(argv[argv.index("--tries") + 1]) if "--tries" in argv else 1
            bf = int(argv[argv.index("--backfill-from") + 1]) if "--backfill-from" in argv else None
            if "--by-year" in argv:            # DE_LU, IT_NORTH history (see outages_by_year)
                mm = float(argv[argv.index("--max-min") + 1]) if "--max-min" in argv else 330
                y1 = int(argv[argv.index("--to-year") + 1]) if "--to-year" in argv else datetime.now(UTC).year
                part = int(argv[argv.index("--part") + 1]) if "--part" in argv else None
                global PART_MONTHS
                PART_MONTHS = int(argv[argv.index("--part-months") + 1]) if "--part-months" in argv else 3
                pdir = argv[argv.index("--parts-dir") + 1] if "--parts-dir" in argv else "parts"
                for z in zones or ["DE_LU", "IT_NORTH"]:
                    if "--merge-parts" in argv:
                        for y in range(bf or 2015, y1 + 1):
                            merge_outage_parts(z, y, argv[argv.index("--merge-parts") + 1])
                    else:
                        outages_by_year(token, z, bf or 2015, y1, mm, "--force" in argv, part, pdir)
            else:
                su = float(argv[argv.index("--since-update") + 1]) if "--since-update" in argv else None
                outages(token, first, "--full" in argv, zones, bf, su)
        elif p == "revisions":
            revisions(token, zones)
        else:
            borders(token, p, first, "--force" in argv,
                    argv[argv.index("--border-hub") + 1] if "--border-hub" in argv else "CH")
        print(f"{p}: {time.time() - t:.0f} s", flush=True)
    if FAILED_WINDOWS:
        print(f"::error::{len(FAILED_WINDOWS)} border windows failed: {', '.join(FAILED_WINDOWS[:20])}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
