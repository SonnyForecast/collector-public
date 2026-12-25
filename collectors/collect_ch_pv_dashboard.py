"""Swiss PV production estimate and forecast from the federal energy dashboard (BFE / SFOE open data, 25 Dec 2026).

Public API (no key): https://dashboardenergia.admin.ch/api/v1/datasets/<id>/data (guide: www.bfe-ogd.ch/apiguide_edb_de_en.pdf)
  pv-stromproduktion-estimate           hourly PV estimate per district (143 districts), from 12 Jul 2026
  pv-stromproduktion-estimate-prognose  district forecast, one run a day (~14:00 UTC, today 00 UTC .. D+5 06 UTC);
                                        the API keeps only the latest run, so each run is stored here as it is fetched.
Outputs (data root = HPFC-data checkout or a local folder):
  data/ch_pv_dashboard/forecast/<yyyy-mm>/<yyyymmddHHMM>.csv.gz   one file per run (reference time), + fetched_utc
  data/ch_pv_dashboard/estimate/<yyyy-mm>.csv.gz                  first-seen value per (datetime_utc, bezirk), + first_seen_utc
Pages are fetched in 6-hour windows (<= 1000 rows each) because the API's offset paging has no stable order.
Logs print counts and dates only."""
import argparse
import glob
import gzip
import json
import os
import time
import urllib.parse
import urllib.request

import pandas as pd

API = "https://dashboardenergia.admin.ch/api/v1/datasets/"
OUT = "data/ch_pv_dashboard"


def get(ds, t0, t1):
    q = urllib.parse.urlencode({"from": t0.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                                "to": (t1 - pd.Timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z"), "limit": 1000})
    for i in range(4):
        try:
            with urllib.request.urlopen(API + ds + "/data?" + q, timeout=60) as r:
                d = json.load(r)["data"]
            if len(d) >= 1000:
                raise RuntimeError("window holds 1000+ rows")
            return d
        except RuntimeError:
            raise
        except Exception as e:  # network / 5xx
            if i == 3:
                raise
            print(f"{ds}: try {i + 1} failed ({type(e).__name__})", flush=True)
            time.sleep(15 * (i + 1))


def pull(ds, start, end):
    rows = []
    for t0 in pd.date_range(start, end, freq="6h", inclusive="left"):
        rows += get(ds, t0, t0 + pd.Timedelta(hours=6))
    df = pd.DataFrame(rows)
    return df.drop_duplicates(["datetime_utc", "bezirk"]) if len(df) else df


def forecast(root, now):
    df = pull("pv-stromproduktion-estimate-prognose", now.floor("D") - pd.Timedelta(days=1), now.floor("D") + pd.Timedelta(days=7))
    if not len(df):
        print("forecast: no rows"); return []
    out = []
    for ref, g in df.groupby("referenz_datetime_utc"):
        r = pd.Timestamp(ref)
        f = os.path.join(root, OUT, "forecast", r.strftime("%Y-%m"), r.strftime("%Y%m%d%H%M") + ".csv.gz")
        if os.path.exists(f):
            print("forecast run", r.strftime("%Y-%m-%d %H:%M"), "already stored"); continue
        os.makedirs(os.path.dirname(f), exist_ok=True)
        g = g.sort_values(["datetime_utc", "bezirk"]).assign(fetched_utc=now.strftime("%Y-%m-%dT%H:%M:%SZ"))
        with gzip.open(f, "wt") as fh:
            g.to_csv(fh, index=False)
        print("forecast run", r.strftime("%Y-%m-%d %H:%M"), len(g), "rows", g.datetime_utc.min()[:13], "..", g.datetime_utc.max()[:13])
        out.append(f)
    return out


def estimate(root, now, start):
    df = pull("pv-stromproduktion-estimate", start, now.floor("h") + pd.Timedelta(hours=1))
    if not len(df):
        print("estimate: no rows"); return []
    df["first_seen_utc"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    df["m"] = df.datetime_utc.str[:7]
    out = []
    for m, g in df.groupby("m"):
        f = os.path.join(root, OUT, "estimate", m + ".csv.gz")
        g = g.drop(columns="m")
        old = pd.read_csv(f, dtype=str) if os.path.exists(f) else None
        allr = g.astype(str) if old is None else pd.concat([old, g.astype(str)]).drop_duplicates(["datetime_utc", "bezirk"], keep="first")
        if old is not None and len(allr) == len(old):
            print("estimate", m, "nothing new"); continue
        os.makedirs(os.path.dirname(f), exist_ok=True)
        with gzip.open(f, "wt") as fh:
            allr.sort_values(["datetime_utc", "bezirk"]).to_csv(fh, index=False)
        print("estimate", m, len(allr), "rows (", len(allr) - (0 if old is None else len(old)), "new )")
        out.append(f)
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.environ.get("DATA_ROOT", "."))
    ap.add_argument("--parts", nargs="*", default=["forecast", "estimate"])
    ap.add_argument("--start", default="", help="estimate start date (default: 4 days back; history 2026-07-01)")
    a = ap.parse_args()
    now = pd.Timestamp.now(tz="UTC")
    start = pd.Timestamp(a.start, tz="UTC") if a.start else now.floor("D") - pd.Timedelta(days=4)
    files = []
    if "forecast" in a.parts:
        files += forecast(a.root, now)
    if "estimate" in a.parts:
        files += estimate(a.root, now, start)
    with open(os.path.join(a.root, ".ch_pv_changed"), "w") as fh:
        fh.write("\n".join(os.path.relpath(f, a.root) for f in files))
    print("files changed:", len(files))
