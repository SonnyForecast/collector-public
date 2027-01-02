#!/usr/bin/env python3
"""OMIE continuous intraday market, Spain and Portugal (public files, attribution "OMIE").

snap      today's price file per round (precios_pibcic_ronda, volume-weighted price of each delivery period in each
          round), read while the day is running. Appends the values not stored yet to
          data/omie/continuous_rounds/<yyyy-mm>.csv.gz: fetched_utc, issued (time in the file header, Madrid), file_day,
          round, day, period, price_es, price_pt. 0.00 means no trade in that zone (or a price of 0).
          Every reading, also one with nothing new, adds a line per file day to continuous_rounds/readings.csv:
          fetched_utc, file_day, issued, last_round (empty = no file yet).
          Rounds of file day F start at 22:00 Madrid on F-1: 24 rounds of 1 h until Sep 2026, 96 of 15 min since. A
          round shows up with the next issue of the file, and OMIE issues it only a few times a day (30 Dec 2026 - 2 Jan 2027:
          about 06:30 and 22:00 Madrid, once 14:21), so fetched_utc is the only valid time of knowledge.
history   monthly archives of all trades (trades_<yyyymm>.zip, published about three months later, since June 2018),
          kept as sums per delivery period and 15 minutes of trading in data/omie/continuous_trades/<yyyy>.csv.gz:
          start_utc, minutes, traded_utc (start of the 15 minutes), zone, vwap, last, qty, n. qty = sum of the file's
          "Cantidad" (the file does not name its unit). A trade between ES and PT
          counts in both zones. Company and unit names are not stored. In the repeated hour of the October clock change
          the trade time is taken as the later of the two.
    python collect_omie_continuous.py snap | history --first 2018-06 [--max-min 240]
Logs: counts and dates only."""
import argparse
import io
import os
import re
import sys
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

U = "https://www.omie.es/es/file-download?parents={p}&filename={f}"
ROOT = Path(os.environ.get("DATA_ROOT", ".")) / "data" / "omie"
MAD = "Europe/Madrid"
ZONES = {"ES": "10YES-REE------0", "PT": "10YPT-REN------W"}
ROUND_KEY = ["file_day", "round", "day", "period"]


def get(s, p, f, tries=4):
    for i in range(tries):
        try:
            r = s.get(U.format(p=p, f=f), timeout=180)
            if r.status_code == 200 and not r.content[:200].lstrip().startswith(b"<"):    # a missing file is a web page
                return r.content
            if r.status_code in (200, 404):
                return None
        except requests.RequestException:
            pass
        time.sleep(5 * (i + 1))
    raise RuntimeError(f"no answer for {f}")


def table(raw):
    d = pd.read_csv(io.StringIO(raw.decode("latin-1")), sep=";", skiprows=2, dtype=str)
    d = d.loc[:, ~d.columns.str.startswith("Unnamed")]
    return d[d.iloc[:, 1].notna()]


def number(x):
    return pd.to_numeric(x.str.replace(".", "", regex=False).str.replace(",", ".", regex=False))


def snap(s):
    now = datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo(MAD)).date()
    out, got, reads = [], 0, []
    for d in (today - timedelta(days=1), today):
        raw = get(s, "precios_pibcic_ronda", f"precios_pibcic_ronda_{d:%Y%m%d}.1")
        if raw is None:
            reads.append((datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), str(d), "", ""))
            print(d, "no file yet"); continue
        m = re.search(r"(\d\d)/(\d\d)/(\d{4}) - (\d\d:\d\d)", raw[:200].decode("latin-1"))
        t = table(raw)
        x = pd.DataFrame({"fetched_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                          "issued": f"{m[3]}-{m[2]}-{m[1]} {m[4]}" if m else "", "file_day": str(d),
                          "round": t["Ronda"].astype(int),
                          "day": pd.to_datetime(t["Fecha"], format="%d/%m/%y").dt.strftime("%Y-%m-%d"),
                          "period": t["Periodo"].astype(int),
                          "price_es": number(t["MedioES"]), "price_pt": number(t["MedioPT"])})
        got += 1; out.append(x)
        reads.append((datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), str(d),
                      x.issued.iloc[0] if len(x) else "", x["round"].max() if len(x) else ""))
        print(d, "issued", x.issued.iloc[0] if len(x) else "-", "rounds to", x["round"].max(), "rows", len(x))
    log = ROOT / "continuous_rounds" / "readings.csv"
    log.parent.mkdir(parents=True, exist_ok=True)
    new = not log.exists()
    with open(log, "a", encoding="utf-8") as h:
        h.write(("fetched_utc,file_day,issued,last_round\n" if new else "") +
                "".join(",".join(map(str, v)) + "\n" for v in reads))
    if not got:
        return 1
    x = pd.concat(out, ignore_index=True)
    for mon, g in x.groupby(x.file_day.str[:7]):
        f = ROOT / "continuous_rounds" / f"{mon}.csv.gz"
        old = pd.read_csv(f, dtype={"file_day": str, "day": str}) if f.exists() else None
        allr = pd.concat([old, g], ignore_index=True) if old is not None else g
        allr = allr.drop_duplicates(ROUND_KEY + ["price_es", "price_pt"], keep="first")     # a changed value = new row
        if old is not None and len(allr) == len(old):
            print(mon, "nothing new"); continue
        f.parent.mkdir(parents=True, exist_ok=True)
        allr.to_csv(f, index=False)
        print(mon, "new rows", len(allr) - (len(old) if old is not None else 0), "file rows", len(allr))
    return 0


def to_utc(naive, second):
    """Madrid wall time -> UTC; `second`: True where the repeated October hour is its second pass."""
    return naive.dt.tz_localize(MAD, ambiguous=~second.to_numpy(), nonexistent="shift_forward").dt.tz_convert("UTC")


def trades(raw):
    t = table(raw)
    if not len(t):
        return None
    c = t["Contrato"].str.extract(r"(\d{8} \d\d:\d\d)([AB]?)-(\d{8} \d\d:\d\d)([AB]?)")
    wall = lambda x: pd.to_datetime(x, format="%Y%m%d %H:%M")  # noqa: E731
    start, end = to_utc(wall(c[0]), c[1] == "B"), to_utc(wall(c[2]), c[3] == "B")
    m = t.iloc[:, 10]                                              # trade time; at midnight sharp only the date
    m = pd.to_datetime(m.where(m.str.len() > 10, m + " 00:00:00"), format="%d/%m/%Y %H:%M:%S")
    traded = to_utc(m, pd.Series(True, index=m.index))
    x = pd.DataFrame({"start_utc": start, "minutes": ((end - start).dt.total_seconds() // 60).astype(int), "t": traded,
                      "p": number(t["Precio"]), "qty": number(t["Cantidad"]),
                      "buy": t["Zona compra"], "sell": t["Zona venta"]})
    x["traded_utc"] = x.t.dt.floor("15min")
    x["pq"] = x.p * x.qty
    out = []
    for z, eic in ZONES.items():
        g = x[(x.buy == eic) | (x.sell == eic)].sort_values("t", kind="stable")
        a = g.groupby(["start_utc", "minutes", "traded_utc"]).agg(pq=("pq", "sum"), qty=("qty", "sum"), last=("p", "last"),
                                                                  n=("p", "size")).reset_index()
        a["zone"] = z; a["vwap"] = (a.pq / a.qty).round(2); a["qty"] = a.qty.round(1)
        out.append(a)
    a = pd.concat(out, ignore_index=True)
    late = ((x.t - x.start_utc).dt.total_seconds() > 0).sum()
    return a[["start_utc", "minutes", "traded_utc", "zone", "vwap", "last", "qty", "n"]], int(late), len(x)


def history(s, first, max_min):
    t0, bad = time.time(), 0
    folder = ROOT / "continuous_trades"; folder.mkdir(parents=True, exist_ok=True)
    done_f = folder / "months.csv"
    done = pd.read_csv(done_f) if done_f.exists() else pd.DataFrame(columns=["month", "days", "trades"])
    months = [str(p) for p in pd.period_range(first, datetime.now(timezone.utc).strftime("%Y-%m"), freq="M")
              if str(p) not in set(done.month)]
    byyear = {}
    for mon in months:
        if (time.time() - t0) / 60 > max_min:
            print("time limit, stopped before", mon); break
        raw = get(s, "trades", f"trades_{mon.replace('-', '')}.zip")
        if raw is None:
            print(mon, "not published"); continue
        z, parts, n, late, days = zipfile.ZipFile(io.BytesIO(raw)), [], 0, 0, 0
        try:
            for name in sorted(z.namelist()):
                r = trades(z.read(name))
                if r:
                    parts.append(r[0]); late += r[1]; n += r[2]; days += 1
        except Exception as e:                                     # one bad month must not stop the others
            print(mon, "parse failed:", type(e).__name__); bad += 1; continue
        if not parts:
            print(mon, "no trades"); continue
        a = pd.concat(parts, ignore_index=True)
        byyear.setdefault(mon[:4], []).append(a)
        done.loc[len(done)] = [mon, days, n]
        print(mon, days, "days", n, "trades", len(a), "rows", late, "after delivery start", flush=True)
    for y, parts in byyear.items():
        f = folder / f"{y}.csv.gz"
        new = pd.concat(parts, ignore_index=True)
        for c in ("start_utc", "traded_utc"):
            new[c] = new[c].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        old = [pd.read_csv(f)] if f.exists() else []
        out = pd.concat(old + [new], ignore_index=True).drop_duplicates(["start_utc", "minutes", "traded_utc", "zone"],
                                                                       keep="last")
        out.sort_values(["start_utc", "minutes", "traded_utc", "zone"]).to_csv(f, index=False)
        print(y, len(out), "rows,", round(f.stat().st_size / 1e6, 1), "MB")
    done.sort_values("month").to_csv(done_f, index=False)
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["snap", "history"])
    ap.add_argument("--first", default="2018-06"); ap.add_argument("--max-min", type=float, default=240)
    a = ap.parse_args()
    s = requests.Session(); s.headers.update({"User-Agent": "research (SonnyForecast collector-public)"})
    return snap(s) if a.what == "snap" else history(s, a.first, a.max_min)


if __name__ == "__main__":
    sys.exit(main())
