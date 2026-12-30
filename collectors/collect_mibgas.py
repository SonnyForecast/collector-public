#!/usr/bin/env python3
"""MIBGAS (Iberian gas exchange) daily prices for delivery at the Spanish hub PVB, from the free yearly files.

Source: https://www.mibgas.es/en/file-access (AGNO_<year>/XLS/MIBGAS_Data_<year>.xlsx, from Dec 2015). The files' own notice: public
information may be used freely if its original content is respected; cite the source (MIBGAS).

Output data/gas/mibgas_pvb.csv.gz, one row per trading day and product (GDAES_D+1 next day, GMAES next month, ...):
    trade_date, product, first_delivery, last_delivery, reference (volume-weighted), auction, last, bid, ask, last_source,
    max, min, volume_mwh, eod, version, fetched_utc
Values are kept as published (a day without trades has volume 0 and often no price). A changed row is added as a new version, so
version 1 stays the first one seen. The files hold no publication time: fetched_utc is a real "seen by" time only for days collected
daily; in the history it is the time of the download.

    python collect_mibgas.py [--first-year 2015]      # default: this year and, in January, last year
Logs: counts and dates only.
"""
import argparse
import io
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import openpyxl
import pandas as pd
import requests

OUT = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent)) / "data" / "gas" / "mibgas_pvb.csv.gz"
URL = "https://www.mibgas.es/en/file-access/MIBGAS_Data_{y}.xlsx?path=AGNO_{y}/XLS"
COLS = [("trade_date", r"trading day"), ("product", r"product"), ("place", r"place of delivery"), ("area", r"area"),
        ("first_delivery", r"first day delivery"), ("last_delivery", r"last day delivery"),
        ("reference", r"(daily )?reference price"), ("auction", r"(daily )?auction price"), ("last", r"last (daily )?price"),
        ("bid", r"bid"), ("ask", r"ask"), ("last_source", r"source"), ("max", r"maximum (daily )?price"),
        ("min", r"minimum (daily )?price"), ("volume_mwh", r"(daily )?volume traded"), ("eod", r"eod price")]
KEY = ["trade_date", "product", "first_delivery"]
NUM = ["reference", "auction", "last", "bid", "ask", "max", "min", "volume_mwh", "eod"]
VAL = ["last_delivery", *NUM[:5], "last_source", *NUM[5:]]
ORDER = [*KEY, *VAL, "version", "fetched_utc"]


def download(year):
    for k in range(4):
        try:
            r = requests.get(URL.format(y=year), timeout=180)
            r.raise_for_status()
            if r.content[:2] != b"PK":
                raise ValueError("not an xlsx file")
            return r.content
        except (requests.RequestException, ValueError) as e:
            err = type(e).__name__
            time.sleep(10 * (k + 1))
    raise RuntimeError(f"{year}: download failed ({err})")


def parse(content):
    """All rows of the hub sheet ('Trading Data', later '... PVB', '... PVB&VTP') with delivery at PVB."""
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    names = [n for n in ("Trading Data PVB&VTP", "Trading Data PVB", "Trading Data") if n in wb.sheetnames]
    if not names:
        raise RuntimeError("hub sheet not found")
    it = wb[names[0]].iter_rows(values_only=True)
    head, idx = None, {}
    for row in it:
        if row and any(isinstance(c, str) and c.strip().lower() == "trading day" for c in row):
            head = [re.sub(r"\s*\[.*", "", re.sub(r"\s+", " ", str(c or ""))).strip().lower() for c in row]
            break
    if head is None:
        raise RuntimeError("header row not found")
    for name, pat in COLS:
        hit = [i for i, h in enumerate(head) if re.fullmatch(pat, h)]
        if len(hit) > 1:
            raise RuntimeError(f"column {name} found {len(hit)} times")
        if hit:
            idx[name] = hit[0]
    need = {"trade_date", "product", "place", "first_delivery", "last_delivery", "reference", "last", "volume_mwh"} - set(idx)
    if need:
        raise RuntimeError(f"columns missing: {sorted(need)}")
    rows = [[r[i] if i < len(r) else None for i in idx.values()] for r in it if r and r[idx["trade_date"]] is not None]
    d = pd.DataFrame(rows, columns=list(idx))
    d = d[(d.place == "PVB") & (d.area.fillna("ES") == "ES" if "area" in d else True)].copy()
    for c in ("trade_date", "first_delivery", "last_delivery"):
        d[c] = pd.to_datetime(d[c], dayfirst=True).dt.strftime("%Y-%m-%d")
    for c in NUM:
        d[c] = pd.to_numeric(d[c], errors="coerce") if c in d else float("nan")
    if "last_source" not in d:
        d["last_source"] = ""
    d["last_source"] = d.last_source.fillna("").astype(str)
    if d.duplicated(KEY).any():
        raise RuntimeError(f"{int(d.duplicated(KEY).sum())} repeated rows")
    return d[KEY + VAL]


def merge(old, new, now):
    new = new.assign(version=1, fetched_utc=now)
    if old is None or old.empty:
        return new[ORDER], len(new), 0
    cur = old.sort_values("version").drop_duplicates(KEY, keep="last").set_index(KEY)
    n = new.set_index(KEY)
    both = n.index.intersection(cur.index)
    a, b = n.loc[both, VAL], cur.loc[both, VAL]
    diff = pd.Series(False, index=both)
    for c in VAL:
        diff |= ((a[c] - b[c]).abs() > 1e-6) | (a[c].isna() != b[c].isna()) if c in NUM else a[c] != b[c]
    rev = n.loc[diff[diff].index].copy()
    rev["version"] = cur.loc[rev.index, "version"] + 1
    add = n.loc[n.index.difference(cur.index)]
    out = pd.concat([old[ORDER], add.reset_index()[ORDER], rev.reset_index()[ORDER]], ignore_index=True)
    return out, len(add), len(rev)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--first-year", type=int, default=None)
    a = ap.parse_args()
    t = datetime.now(timezone.utc)
    old = pd.read_csv(OUT, dtype={"last_source": str}, keep_default_na=True) if OUT.exists() else None
    if old is not None:
        old["last_source"] = old.last_source.fillna("")
    rc = 0
    for y in range(a.first_year or (t - timedelta(days=10)).year, t.year + 1):
        try:
            new = parse(download(y))
        except RuntimeError as e:
            print(f"{y}: {e}")
            # the file of a new year appears with its first trading day
            rc |= not (y == t.year and t.month == 1 and t.day <= 5)
            continue
        old, n, r = merge(old, new, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        print(f"{y}: {len(new)} rows, {new.trade_date.nunique()} trading days {new.trade_date.min()} to {new.trade_date.max()}, "
              f"{n} new, {r} changed", flush=True)
        time.sleep(2)
    if old is not None and len(old):
        OUT.parent.mkdir(parents=True, exist_ok=True)
        old.sort_values(KEY + ["version"]).to_csv(OUT, index=False, compression={"method": "gzip", "mtime": 0})
        print(f"stored {len(old)} rows, last trading day {old.trade_date.max()}")
    return int(rc)


if __name__ == "__main__":
    sys.exit(main())
