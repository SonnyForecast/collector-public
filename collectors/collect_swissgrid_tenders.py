#!/usr/bin/env python3
"""Swissgrid ancillary-service auction results: FCR (PRL), aFRR (SRL), mFRR (TRL) capacity, per auction and block
(thread "Build CH balancing and fundamentals forecasts", 12 Dec 2026: ENTSO-E publishes the CH FCR capacity price
~2 days and the aFRR price ~1 day after the auction; Swissgrid's results file has them right after the auction, and
its values equal ENTSO-E's: FCR = CH settlement price per MWh*, aFRR = awarded-volume-weighted capacity price / 4).

Source (link scraped from the page: the /dam/jcr:<id>/ part changes with every update):
  https://www.swissgrid.ch/en/home/customers/topics/ancillary-services/tenders.html
    <Y>-PRL-SRL-TRL-Ergebnis.zip   current year, one row per bid (all FCR-cooperation countries for PRL)
    Archiv-Ergebnisse.zip          earlier years (2015 ->), same layout          (--history)
Columns of the source: Ausschreibung; Beschreibung; Angebotenes Volumen; Einheit; Zugesprochenes Volumen; Einheit;
Leistungspreis; Einheit; Kosten; Einheit; Preis; Einheit; Land; Angebotspreis; Einheit; Teilbarkeit.

Writes data/swissgrid/tenders/as_results_<Y>.csv.gz, one row per (auction, description):
  auction, product (PRL/SRL/TRL/TRL-), delivery_date (daily auctions) or week (KW auctions), direction (UP/DOWN/SYM),
  block ("00-04" ... or "" for whole-period products), n_bids, vol_offered_mw, vol_awarded_mw (all countries),
  vol_awarded_ch_mw, cap_price_vw (awarded-volume-weighted capacity price per MW for the product period, CH bids),
  cap_price_max (highest awarded CH capacity price), price_mwh_ch (the "Preis" column of CH rows, per MW and hour;
  for PRL the CH settlement price), currency, cap_unit, price_unit
and data/swissgrid/tenders/first_seen.csv (auction, first_seen_utc = fetch time, file_last_modified_utc = the results
file's Last-Modified header when the auction first appeared: an upper bound of its publication time).
    python collect_swissgrid_tenders.py              # current-year file
    python collect_swissgrid_tenders.py --history    # also the archive (2015 ->)
    python collect_swissgrid_tenders.py --dry-run    # fetch + parse, print counts, write nothing
Licence: Swissgrid states no open licence -> research use only (claude/data-licences.md). Logs: counts, dates only."""
import argparse
import io
import os
import re
import sys
import zipfile
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import pandas as pd
import requests

BASE = "https://www.swissgrid.ch"
PAGE = "/en/home/customers/topics/ancillary-services/tenders.html"
DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "swissgrid" / "tenders"
UA = {"User-Agent": "Mozilla/5.0 (research data collector)"}
COLS = ["auction", "desc", "vol_off", "u1", "vol_aw", "u2", "cap_price", "cap_unit", "cost", "u4", "price", "price_unit",
        "country", "bid_price", "u5", "divisible"]
YEARFILE = re.compile(r"^(\d{4})[-_]PRL[-_]SRL[-_]TRL[-_]Ergebnis\.csv$", re.I)


def get(url, tries=4):
    last = ""
    for _ in range(tries):
        try:
            r = requests.get(url, headers=UA, timeout=300)
            if r.status_code == 200:
                return r
            last = str(r.status_code)
        except requests.RequestException as e:
            last = type(e).__name__
    raise RuntimeError(f"swissgrid: {last}")


def links():
    html = get(BASE + PAGE).content.decode("utf-8", "replace")
    out = sorted(set(re.findall(r'href="([^"]+(?:PRL-SRL-TRL-Ergebnis|Archiv-Ergebnisse)\.(?:zip|csv))"', html, re.I)))
    return [u if u.startswith("http") else BASE + u for u in out]


def num(s):
    return pd.to_numeric(s.str.replace("'", "", regex=False).str.replace(",", ".", regex=False).str.strip(),
                         errors="coerce")


def parse(raw):
    d = pd.read_csv(io.BytesIO(raw), sep=";", dtype=str, encoding="latin1", header=0, on_bad_lines="skip")
    d = d.iloc[:, :len(COLS)]
    d.columns = COLS[:d.shape[1]]
    d = d[d.auction.notna() & d.desc.notna()].copy()
    for c in ("vol_off", "vol_aw", "cap_price", "price"):
        d[c] = num(d[c])
    d["country"] = d.get("country", pd.Series("CH", index=d.index)).fillna("CH").str.strip()
    return d


def aggregate(d):
    d = d.copy()
    d["auction"] = d.auction.str.strip()
    d["desc"] = d.desc.str.strip()
    ch = d[d.country == "CH"]
    aw = ch[ch.vol_aw > 0]
    g_all = d.groupby(["auction", "desc"])
    out = pd.DataFrame({"n_bids": g_all.size(), "vol_offered_mw": g_all.vol_off.sum(), "vol_awarded_mw": g_all.vol_aw.sum()})
    out["vol_awarded_ch_mw"] = aw.groupby(["auction", "desc"]).vol_aw.sum()
    w = aw.assign(c=aw.vol_aw * aw.cap_price).groupby(["auction", "desc"])
    out["cap_price_vw"] = w.c.sum() / w.vol_aw.sum()
    out["cap_price_max"] = w.cap_price.max()
    out["price_mwh_ch"] = (aw.assign(c=aw.vol_aw * aw.price).groupby(["auction", "desc"]).c.sum()
                           / w.vol_aw.sum())
    out["cap_unit"] = ch.groupby(["auction", "desc"]).cap_unit.first()
    out["price_unit"] = ch.groupby(["auction", "desc"]).price_unit.first()
    out = out.reset_index()
    a = out.auction.str.extract(r"^(PRL|SRL|TRL-?)_(\d\d)_(?:(\d\d)_(\d\d)|KW(\d\d))")
    out.insert(1, "product", a[0])
    yy = "20" + a[1]
    out.insert(2, "delivery_date", pd.to_datetime(yy + "-" + a[2] + "-" + a[3], errors="coerce").dt.date)
    out.insert(3, "week", (yy + "-W" + a[4]).where(a[4].notna(), ""))
    dirn = out.desc.str.extract(r"\b(UP|DOWN)\b", flags=re.I)[0].str.upper().fillna("SYM")
    out.insert(4, "direction", dirn)
    b = out.desc.str.extract(r"(\d\d):00 bis (\d\d):00")
    out.insert(5, "block", (b[0] + "-" + b[1]).fillna(""))
    out["currency"] = out.cap_unit.str.extract(r"^(EUR|CHF)", expand=False)
    return out.drop(columns=["desc"]).sort_values(["product", "auction", "direction", "block"])


def files_from(url, history):
    r = get(url)
    lm = r.headers.get("Last-Modified")
    lm = parsedate_to_datetime(lm).astimezone(timezone.utc) if lm else None
    raw = r.content
    if url.lower().endswith(".csv"):
        name = url.rsplit("/", 1)[-1]
        if YEARFILE.match(name):
            yield int(YEARFILE.match(name).group(1)), raw, lm
        return
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for n in z.namelist():
            m = YEARFILE.match(Path(n).name)
            if m and (history or "Archiv" not in url):
                yield int(m.group(1)), z.read(n), lm


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--history", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    urls = [u for u in links() if a.history or "Archiv" not in u]
    print(f"links: {len(urls)}")
    if not urls:
        sys.exit("swissgrid tenders: no results link found on the page")
    OUT.mkdir(parents=True, exist_ok=True)
    fs_path = OUT / "first_seen.csv"
    fs = pd.read_csv(fs_path, dtype=str) if fs_path.exists() else pd.DataFrame(
        columns=["auction", "first_seen_utc", "file_last_modified_utc"])
    seen = set(fs.auction)
    first_run = not fs_path.exists()  # auctions already in the file at the first run: publication time unknown
    new_fs = []
    for url in urls:
        for year, raw, lm in files_from(url, a.history):
            agg = aggregate(parse(raw))
            d = agg.delivery_date.dropna()
            print(f"{year}: {len(agg)} rows, {agg.auction.nunique()} auctions, products "
                  f"{','.join(sorted(agg['product'].dropna().unique()))}, days {d.min()}..{d.max()}")
            if "Archiv" not in url:
                for au in sorted(set(agg.auction) - seen):
                    new_fs.append({"auction": au, "first_seen_utc": "before_collector" if first_run else now.isoformat(),
                                   "file_last_modified_utc": lm.isoformat() if lm else ""})
                    seen.add(au)
            if a.dry_run:
                continue
            p = OUT / f"as_results_{year}.csv.gz"
            if p.exists():  # newer fetch wins per (auction, product row)
                old = pd.read_csv(p, dtype={"week": str, "block": str}, keep_default_na=False, na_values=[""])
                key = ["auction", "direction", "block"]
                agg = pd.concat([old, agg.astype(object)], ignore_index=True)
                agg["block"] = agg.block.fillna("")
                agg = agg.drop_duplicates(key, keep="last").sort_values(["product", "auction", "direction", "block"])
            agg.to_csv(p, index=False, float_format="%.4f", compression="gzip")
    print(f"new auctions: {len(new_fs)}")
    if new_fs and not a.dry_run:
        pd.concat([fs, pd.DataFrame(new_fs)], ignore_index=True).to_csv(fs_path, index=False)


if __name__ == "__main__":
    main()
