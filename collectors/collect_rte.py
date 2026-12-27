#!/usr/bin/env python3
"""RTE (France) peak-day signals, Tempo colours and RTE's own consumption forecasts (30 Nov 2026).

Writes to DATA_ROOT/data/rte/:
  pp_days.csv            capacity-mechanism peak days since 2017 (PP1 / PP2, and "PP" from 1 Nov 2026), one row per
                         designated day: date, pp1, pp2, pp, annee_livraison, mecanisme (Jour Tempo's compilation of
                         RTE's published signals, jourtempo.fr/api/v1/pp-jours.csv; no publication time)
  tempo_days.csv         Tempo colour per day since Sep 2014 from RTE's services portal (services-rte.com, season
                         files): day, colour, key (the portal also lists "<day>-fallback" entries, kept as is)
  tempo_jourtempo.csv    same from Jour Tempo (cross-check): date, couleur, saison
  eco2mix_load_fc.csv    France consumption and RTE's forecasts at eCO2mix resolution since 2012: ts_utc (interval
                         start, UTC; since 4 Dec 2026), ts_local (Europe/Paris wall clock as in the file, kept for
                         French calendar-day features; the autumn DST hour appears twice), consumption, fc_d1
                         ("Prévision J-1"), fc_d ("Prévision J"), src (definitive > consolidated > real-time). Rows in
                         the skipped spring DST hour (filler copies in the source) are dropped. Final published values.
  signal_log.csv         first-seen log of the day-ahead signals (Tempo of tomorrow, peak day of tomorrow / the day
                         after) from every snapshot run: fetched_utc, source, target_day, field, value. A row is added
                         only when (source, target_day, field, value) is new, so fetched_utc is an upper bound on the
                         first-published time (GitHub cron starts late: the bound is loose).
  api_*.csv              RTE data portal (only with secret RTE_CLIENT_B64 = base64 of client_id:client_secret): signal
                         (PP1/PP2 with RTE's own timestamps), tempo_like_calendars, consumption short_term D-2 / D-1
                         (forecast history), flattened raw.

Generation by type and first-published real-time values (ODRE eco2mix datasets): collect_rte_eco2mix.py, own
workflow rte_eco2mix.yml, files data/rte/eco2mix_tr_<year>.csv.gz / eco2mix_def_<year>.csv.gz.

    python collect_rte.py snapshot            # signal log only (seconds)
    python collect_rte.py history             # everything above (a few minutes)
    python collect_rte.py history --api-start 2017-01-01
Logs print counts and date ranges only.
"""
import argparse
import base64  # noqa: F401  (documents the secret format)
import io
import json
import os
import sys
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests

DATA_HOME = Path(os.environ.get("DATA_ROOT", Path(__file__).resolve().parent))
OUT = DATA_HOME / "data" / "rte"
UA = {"User-Agent": "collector-public (github.com/SonnyForecast/collector-public); research use"}
JT = "https://jourtempo.fr/api/v1/"
SRTE = "https://www.services-rte.com/cms/open_data/v1/"
ECO = "https://eco2mix.rte-france.com/download/eco2mix/"
API = "https://digital.iservices.rte-france.com/"


def get(url, tries=4):
    for i in range(tries):
        try:
            r = requests.get(url, headers=UA, timeout=120)
            if r.status_code in (200, 400, 404):
                return r
        except requests.RequestException:
            pass
        time.sleep(5 * (i + 1))
    return None


def now_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- snapshot: first-seen log of day-ahead signals
def flat(prefix, o, out):
    if isinstance(o, dict):
        for k, v in o.items():
            flat(f"{prefix}.{k}" if prefix else str(k), v, out)
    elif isinstance(o, list):
        out[prefix] = json.dumps(o, ensure_ascii=False)[:500]
    else:
        out[prefix] = "" if o is None else str(o)


def snapshot():
    t = now_utc()
    today = datetime.now(timezone(timedelta(hours=1))).date()   # CET date (winter season: signals run Nov-Mar)
    rows = []
    # RTE services portal: today / tomorrow Tempo (and "-fallback" entries)
    r = get(SRTE + "tempoLight")
    if r is not None and r.status_code == 200:
        for k, v in r.json().get("values", {}).items():
            day, field = (k[:10], "tempo" + k[10:]) if len(k) >= 10 else (k, "tempo")
            rows.append(("services-rte", day, field, str(v)))
    # Jour Tempo pp.json and tempo.json: today / tomorrow blocks (peak day and colour, with their own update times)
    for name in ("pp.json", "tempo.json"):
        r = get(JT + name)
        if r is None or r.status_code != 200:
            continue
        j = r.json()
        for blk, off in (("aujourdhui", 0), ("demain", 1), ("apres_demain", 2)):
            if isinstance(j.get(blk), dict):
                f = {}
                flat("", j[blk], f)
                day = f.get("date", (today + timedelta(days=off)).isoformat())[:10]
                for k, v in f.items():
                    if k != "date":
                        rows.append((f"jourtempo/{name}", day, f"{blk}.{k}", v))
        cal = j.get("calendrier")
        if isinstance(cal, dict):
            cal = [{"date": k, **(v if isinstance(v, dict) else {"value": v})} for k, v in cal.items()]
        if isinstance(cal, list) and name == "pp.json":
            for it in cal:
                if isinstance(it, dict) and "date" in it:
                    f = {}
                    flat("", it, f)
                    for k, v in f.items():
                        if k != "date":
                            rows.append((f"jourtempo/{name}", str(it["date"])[:10], f"calendrier.{k}", v))
        for k in ("maj_rte", "collecte_le", "dernier_pp"):
            if k in j:
                f = {}
                flat(k, j[k], f)
                for kk, v in f.items():
                    rows.append((f"jourtempo/{name}", today.isoformat(), kk, v))
    # eCO2mix real-time file: last day that already has RTE's D-1 forecast ("Prévision J-1") -> its first-seen time
    r = get(ECO + "eCO2mix_RTE_En-cours-TR.zip")
    if r is not None and r.status_code == 200 and r.content[:2] == b"PK":
        try:
            d = read_eco2mix(r.content, "realtime").dropna(subset=["fc_d1"])
            rows.append(("eco2mix-tr", d.ts_local.max()[:10], "fc_d1_published", "yes"))
        except Exception as e:  # noqa: BLE001
            print("eco2mix TR snapshot failed:", type(e).__name__)
    new = pd.DataFrame(rows, columns=["source", "target_day", "field", "value"])
    new.insert(0, "fetched_utc", t)
    p = OUT / "signal_log.csv"
    if p.exists():
        old = pd.read_csv(p, dtype=str, keep_default_na=False)
        key = ["source", "target_day", "field", "value"]
        seen = set(map(tuple, old[key].values))
        new = new[[tuple(x) not in seen for x in new[key].values]]
        out = pd.concat([old, new], ignore_index=True)
    else:
        out = new
    # volatile fields (collection times) would add a row every run: keep only the latest of those per source/day
    vol = out.field.str.contains("collecte_le|verifie_le|perime_apres|maj_rte", regex=True)
    out = pd.concat([out[~vol], out[vol].drop_duplicates(["source", "target_day", "field"], keep="last")])
    out.sort_values(["target_day", "source", "field", "fetched_utc"]).to_csv(p, index=False)
    print(f"snapshot {t}: {len(rows)} values, {len(new)} new rows, log {len(out)} rows")


# ---------------------------------------------------------------- history files
def pp_and_tempo():
    r = get(JT + "pp-jours.csv")
    if r is not None and r.status_code == 200 and r.text.startswith("date"):
        df = pd.read_csv(io.StringIO(r.text), dtype=str)
        df.to_csv(OUT / "pp_days.csv", index=False)
        print(f"pp_days: {len(df)} rows {df.date.min()} .. {df.date.max()}, columns {list(df.columns)}")
    r = get(JT + "tempo-historique.csv")
    if r is not None and r.status_code == 200 and r.text.startswith("date"):
        df = pd.read_csv(io.StringIO(r.text), dtype=str)
        df.to_csv(OUT / "tempo_jourtempo.csv", index=False)
        print(f"tempo_jourtempo: {len(df)} rows {df.date.min()} .. {df.date.max()}")
    rows = []
    y1 = date.today().year if date.today().month >= 9 else date.today().year - 1
    for y in range(2014, y1 + 1):
        r = get(SRTE + f"tempo?season={y}-{y + 1}")
        if r is None or r.status_code != 200:
            print(f"tempo season {y}-{y + 1}: none"); continue
        for k, v in r.json().get("values", {}).items():
            rows.append((k[:10], str(v), k))
    if rows:
        df = pd.DataFrame(rows, columns=["day", "colour", "key"]).drop_duplicates("key", keep="last")
        df.sort_values(["day", "key"]).to_csv(OUT / "tempo_days.csv", index=False)
        main = df[df.key == df.day]
        print(f"tempo_days (services-rte): {len(main)} days {main.day.min()} .. {main.day.max()}, "
              f"colours {main.colour.value_counts().to_dict()}, fallback keys {int((df.key != df.day).sum())}")


def read_eco2mix(b, src):
    z = zipfile.ZipFile(io.BytesIO(b))
    out = []
    for n in z.namelist():
        txt = z.read(n).decode("latin-1", "replace")
        lines = [l for l in txt.splitlines() if l.count("\t") > 5]
        df = pd.read_csv(io.StringIO("\n".join(lines)), sep="\t", dtype=str, index_col=False)
        cols = {c: c.strip() for c in df.columns}
        df = df.rename(columns=cols)
        need = ["Date", "Heures", "Consommation", "Prévision J-1", "Prévision J"]
        if not all(c in df.columns for c in need):
            print(f"   {n}: columns missing"); continue
        d = df[need].copy()
        d.columns = ["date", "hour", "consumption", "fc_d1", "fc_d"]
        ok = d.date.str.match(r"\d{4}-\d{2}-\d{2}", na=False)
        if not ok.any():
            print(f"   {n}: no ISO dates (date column looks like {str(d.date.iloc[0])[:3]}..)"); continue
        d = d[ok]
        d["ts_local"] = d.date + " " + d.hour.str.slice(0, 5)
        for c in ("consumption", "fc_d1", "fc_d"):
            d[c] = pd.to_numeric(d[c], errors="coerce")
        d = d.dropna(subset=["consumption", "fc_d1", "fc_d"], how="all")
        d["src"] = src
        d["ts_utc"] = paris_to_utc(d.ts_local)
        nx = int(d.ts_utc.isna().sum())
        if nx:        # wall-clock times that do not exist (spring DST hour): filler rows in the file, dropped
            print(f"   {n}: {nx} rows in the skipped spring DST hour dropped")
        d = d.dropna(subset=["ts_utc"])
        out.append(d[["ts_utc", "ts_local", "consumption", "fc_d1", "fc_d", "src"]])
    return pd.concat(out) if out else pd.DataFrame()


def paris_to_utc(ts_local):
    """Europe/Paris wall-clock strings (file order) -> UTC strings "YYYY-MM-DD HH:MM:SS+00:00". The repeated autumn hour
    (02:00-02:59 twice) is summer time at its first occurrence and winter time at the second; times in the skipped
    spring hour become NaN. Added 4 Dec 2026."""
    t = pd.to_datetime(ts_local, format="%Y-%m-%d %H:%M")
    first = (t.groupby(t).cumcount() == 0).to_numpy()          # first occurrence of a wall-clock time = DST
    u = t.dt.tz_localize("Europe/Paris", ambiguous=first, nonexistent="NaT").dt.tz_convert("UTC")
    return u.dt.strftime("%Y-%m-%d %H:%M:%S+00:00").where(u.notna())


def eco2mix(first_year=2012):
    parts = []
    for y in range(first_year, date.today().year):
        r = get(ECO + f"eCO2mix_RTE_Annuel-Definitif_{y}.zip")
        if r is None or r.status_code != 200 or r.content[:2] != b"PK":
            print(f"eco2mix {y}: none"); continue
        parts.append(read_eco2mix(r.content, "definitive"))
    for name, src in (("En-cours-Consolide", "consolidated"), ("En-cours-TR", "realtime")):
        r = get(ECO + f"eCO2mix_RTE_{name}.zip")
        if r is not None and r.status_code == 200 and r.content[:2] == b"PK":
            parts.append(read_eco2mix(r.content, src))
    if not parts:
        return
    df = pd.concat(parts)
    rank = {"definitive": 0, "consolidated": 1, "realtime": 2}
    df["_r"] = df.src.map(rank)
    df = df.sort_values(["ts_utc", "_r"]).drop_duplicates("ts_utc").drop(columns="_r")
    df.to_csv(OUT / "eco2mix_load_fc.csv.gz", index=False)
    print(f"eco2mix_load_fc: {len(df)} rows {df.ts_utc.min()} .. {df.ts_utc.max()} UTC, "
          f"fc_d1 non-null {int(df.fc_d1.notna().sum())}, by source {df.src.value_counts().to_dict()}")


# ---------------------------------------------------------------- RTE data portal (optional)
def api_token():
    b = os.environ.get("RTE_CLIENT_B64", "").strip()
    if not b:
        return None
    r = requests.post(API + "token/oauth/", headers={"Authorization": f"Basic {b}",
                      "Content-Type": "application/x-www-form-urlencoded"}, timeout=60)
    print("RTE API token:", r.status_code)
    return r.json()["access_token"] if r.ok else None


def api_iso(d):
    return pd.Timestamp(d).tz_localize("Europe/Paris").isoformat()


def api_fetch(tok, path, start, end, step_days, extra=""):
    rows, d, fails = [], pd.Timestamp(start), 0
    h = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}
    while d < pd.Timestamp(end):
        e = min(d + pd.Timedelta(days=step_days), pd.Timestamp(end))
        url = f"{API}open_api/{path}?start_date={api_iso(d)}&end_date={api_iso(e)}{extra}".replace("+", "%2B")
        r = requests.get(url, headers=h, timeout=120)
        if r.status_code == 200:
            j = r.json()
            for top, lst in j.items():
                for blk in (lst if isinstance(lst, list) else [lst]):
                    base = {k: v for k, v in blk.items() if not isinstance(v, list)} if isinstance(blk, dict) else {}
                    inner = [v for v in blk.values() if isinstance(v, list)] if isinstance(blk, dict) else []
                    if not inner:
                        f = {}; flat("", blk, f); rows.append({"block": top, **f})
                    for lst2 in inner:
                        for it in lst2:
                            f = {}; flat("", base, f); g = {}; flat("", it, g)
                            rows.append({"block": top, **{f"blk.{k}": v for k, v in f.items()}, **g})
        else:
            fails += 1
            if fails <= 3:
                print(f"   {path} {d.date()}: HTTP {r.status_code}")
        d = e
        time.sleep(0.5)
    return pd.DataFrame(rows)


def api(start):
    tok = api_token()
    if not tok:
        print("RTE data-portal API skipped (no RTE_CLIENT_B64 or token refused)"); return
    end = (pd.Timestamp.today().normalize() + pd.Timedelta(days=3)).date()
    jobs = [("api_signal.csv", "signal/v1/signals", start, 31, ""),
            ("api_tempo.csv", "tempo_like_supply_contract/v1/tempo_like_calendars", "2014-09-01", 366, ""),
            ("api_short_term_d2.csv.gz", "consumption/v1/short_term", start, 7, "&type=D-2"),
            ("api_short_term_d1.csv.gz", "consumption/v1/short_term", start, 7, "&type=D-1")]
    for fn, path, s, step, extra in jobs:
        df = api_fetch(tok, path, s, end, step, extra)
        if len(df):
            df.to_csv(OUT / fn, index=False)
        print(f"{fn}: {len(df)} rows, columns {list(df.columns)[:12]}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["snapshot", "history"])
    ap.add_argument("--api-start", default="2017-01-01")
    ap.add_argument("--eco2mix-from", type=int, default=2012)
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    snapshot()
    if a.mode == "history":
        pp_and_tempo()
        eco2mix(a.eco2mix_from)
        api(a.api_start)


if __name__ == "__main__":
    sys.exit(main())
