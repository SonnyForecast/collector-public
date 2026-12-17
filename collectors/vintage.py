#!/usr/bin/env python3
"""As-fetched data vintages (thread "Keep as-fetched data next to corrected data", user go 7 Dec 2026).

Why: most collectors overwrite their files with the latest source values (TSO revisions, re-published forecasts,
dropped points), so a backtest reading those files sees corrected data it could not have had at the issue time.
This module keeps, next to the current files and never instead of them, three things:

  L0 raw as-fetched  data/vintage/raw/<tag>/<yyyy-mm>/<yyyymmddTHHMMSSZ>.csv.gz
                     one new file per capture, never rewritten (append-only at file level; checked by `verify`).
                     Long format: fetched_utc, file, key, field, value, old. A row = a (file, key, field) value that was
                     new or changed since the previous capture; value empty = the source no longer gives it (dropped).
                     `old` is the value it replaced (empty for new values), so a revision can be read in one row.
                     fetched_utc is the capture time, just after the collector ran: an upper bound of the fetch time.
  L2 revised         data/vintage/revised/<yyyy-mm-01>/<same relative path as the current file>.csv.gz
                     on the 1st of each month the last REVISED_DAYS days re-fetched from the sources into an empty
                     folder (pure source values, no merge with stored ones), written as a dated snapshot (`revised`).
  L1 cleaned         not stored: rebuilt on read by the backtest reader (spot-ensemble CH/harness/vintage.py) from L0
                     plus logged deterministic rules. Holes are left missing or filled from a second real source,
                     tagged (user's card, 7 Dec 2026 09:42 UTC); never made-up or model-made values.

Workflow use (any collector workflow, data checkout in DATA_ROOT):
    python vintage.py stash   --root $DATA_ROOT --stash $RUNNER_TEMP/vstash        # before the collectors run
    python vintage.py capture --root $DATA_ROOT --stash $RUNNER_TEMP/vstash --tag entsoe_market   # before each commit
        (writes the L0 file for everything that changed since the stash, then refreshes the stash)
    python vintage.py revised --fetched DIR --root $DATA_ROOT [--days 42]         # monthly L2 snapshot from DIR
    python vintage.py backfill --repo <HPFC-data clone with history> --root $DATA_ROOT [--since 2026-10-01]
        (one-off: rebuilds L0 from the git history of the watched files; fetched_utc = commit time, tag git_history)
    python vintage.py verify  --repo <HPFC-data clone> [--since 8.days]   # fails if a vintage file was changed/deleted
Public repository: logs show counts and file names only, never values.
"""
from __future__ import annotations

import argparse
import filecmp
import fnmatch
import io
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

RAW = Path("data/vintage/raw")
REVISED = Path("data/vintage/revised")
REVISED_DAYS = 42            # user, 7 Dec 2026: "the 1st of each month, the 6 weeks back"
BASELINE_DAYS = 60           # first capture of a file without stash/history: keep only its last 60 days as baseline
TOL = 1e-6                   # values are stored rounded; smaller differences are float noise

# Watched files (relative to the data root). {Y} = current and previous UTC year (the years collectors refresh).
# Keys: the columns that identify a row; the other numeric columns are the fields. "json_ec" = Energy-Charts format.
WATCH = [
    ("data/entsoe/load_*_{Y}.csv", ["ts_utc"]),
    ("data/entsoe/europe/gen_*_{Y}.csv", ["ts_utc"]),
    ("data/entsoe/europe/load_*_{Y}.csv", ["ts_utc"]),
    ("data/entsoe/europe/price_*_{Y}.csv", ["ts_utc"]),
    ("data/entsoe/europe/wsfc_*_{Y}.csv", ["ts_utc"]),
    ("data/entsoe/europe/unitgen_*_{Y}.csv", ["ts_utc"]),
    ("data/entsoe/flows_ch_{Y}.csv", ["ts_utc"]),
    ("data/entsoe/ntc_ch_{Y}.csv", ["ts_utc"]),
    ("data/entsoe/exaa_*.csv", ["ts_utc", "resolution_min"]),
    ("data/entsoe/sdac_*.csv", ["ts_utc", "resolution_min"]),
    ("data/entsoe/reservoirs_*.csv", ["week_start_utc"]),
    ("data/energy_charts/ec_spot_*.json", "json_ec"),
    ("data/energy_charts/fundamentals/gen_*_{Y}.csv.gz", ["ts_utc"]),
    ("data/energinet/*_{Y}.csv", ["ts_utc"]),
    ("data/ida/*/*_{Y}.csv.gz", ["ts_utc"]),
    ("data/hydro_ch/meteoswiss_*_daily.csv", ["date"]),
    ("data/rivers/glofas_discharge_daily.csv", ["date"]),
    # CH balancing (thread "Collect Swissgrid aFRR tender data", 17 Dec 2026): capture time of every aFRR / mFRR
    # capacity and energy price, volume and tender result = upper bound of when it was published (no look-ahead)
    ("data/entsoe/balancing/*_{Y}.csv.gz", ["ts_utc"]),
    ("data/swissgrid/balance/control_energy_{Y}.csv.gz", ["ts_utc"]),
    ("data/swissgrid/balance/control_area_balance_{Y}.csv.gz", ["ts_utc"]),
    ("data/swissgrid/tenders/as_results_*.csv.gz", ["auction", "direction", "block"]),   # also next year's file
]
EXCLUDE = ["*unitgen_names_*", "*_snapped*"]


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def years(t: datetime | None = None) -> list[int]:
    t = t or now_utc()
    return [t.year - 1, t.year]


def spec_of(rel: str):
    """Keys of a watched relative path, or None if the file is not watched."""
    if any(fnmatch.fnmatch(rel, e) for e in EXCLUDE):
        return None
    for pat, keys in WATCH:
        p = pat.replace("{Y}", "[0-9][0-9][0-9][0-9]")
        if fnmatch.fnmatch(rel, p) and rel.count("/") == pat.count("/"):
            return keys
    return None


def watched(root: Path, t: datetime | None = None) -> list[str]:
    out = []
    for pat, _ in WATCH:
        pats = [pat.replace("{Y}", str(y)) for y in years(t)] if "{Y}" in pat else [pat]
        for p in pats:
            out += [f.relative_to(root).as_posix() for f in root.glob(p) if f.is_file()]
    return sorted({r for r in out if spec_of(r) is not None})


# ----------------------------------------------------------------------------------------------------- reading
def read_long(src, rel: str) -> pd.DataFrame:
    """One file (path or bytes) -> long frame key, field, value (value float; key a string, keys joined by '|')."""
    keys = spec_of(rel)
    if isinstance(src, (bytes, bytearray)):
        raw = bytes(src)
        if rel.endswith(".gz"):
            import gzip
            raw = gzip.decompress(raw)
        src = io.BytesIO(raw)
        comp = None
    else:
        comp = "infer"
    if keys == "json_ec":
        j = json.load(src if hasattr(src, "read") else open(src, encoding="utf-8"))
        ts = pd.to_datetime(pd.Series(j.get("unix_seconds", []), dtype="int64"), unit="s", utc=True)
        v = pd.to_numeric(pd.Series(j.get("price", [])), errors="coerce")
        n = min(len(ts), len(v))
        return pd.DataFrame({"key": ts[:n].dt.strftime("%Y-%m-%dT%H:%MZ").values, "field": "price",
                             "value": v[:n].values})
    df = pd.read_csv(src, compression=comp, dtype=str, keep_default_na=False)
    if df.empty:
        return pd.DataFrame(columns=["key", "field", "value"])
    keys = [k for k in keys if k in df.columns] or [df.columns[0]]
    key = df[keys[0]] if len(keys) == 1 else df[keys].agg("|".join, axis=1)
    fields = [c for c in df.columns if c not in keys]
    vals = df[fields].apply(lambda s: pd.to_numeric(s.replace("", None), errors="coerce"))
    vals = vals.loc[:, vals.notna().any() | (df[fields] == "").all()]   # drop text columns (names, flags)
    vals.insert(0, "key", key.values)
    out = vals.melt(id_vars="key", var_name="field", value_name="value")
    return out.drop_duplicates(["key", "field"], keep="last")


def frame_long(df: pd.DataFrame | None) -> pd.DataFrame | None:
    """Wide frame indexed by UTC time (as the collectors hold it in memory) -> long key, field, value."""
    if df is None:
        return None
    d = df.copy()
    d.index = pd.DatetimeIndex(d.index).strftime("%Y-%m-%d %H:%M:%S+00:00")    # same text as the stored CSV
    d.index.name = "key"
    out = d.reset_index().melt(id_vars="key", var_name="field", value_name="value")
    out["value"] = pd.to_numeric(out.value, errors="coerce")
    return out


def frame_rows(rel: str, old: pd.DataFrame | None, new: pd.DataFrame) -> pd.DataFrame:
    """Vintage rows for an in-memory fetch (new) vs the stored values of the same hours (old)."""
    d = diff(frame_long(old), frame_long(new))
    d.insert(0, "file", rel)
    return d


def diff(old: pd.DataFrame | None, new: pd.DataFrame) -> pd.DataFrame:
    """Rows of new that are new or changed vs old, plus values old had and new dropped (value NaN)."""
    if old is None or old.empty:
        d = new[new.value.notna()].copy()
        d["old"] = float("nan")
        return d
    m = old.merge(new, on=["key", "field"], how="outer", suffixes=("_old", ""))
    a, b = m.value_old, m.value
    changed = (b.notna() & a.isna()) | (a.notna() & b.isna()) | ((a - b).abs() > TOL * a.abs().clip(lower=1))
    d = m.loc[changed, ["key", "field", "value", "value_old"]].rename(columns={"value_old": "old"})
    return d


def write_raw(root: Path, tag: str, rows: list[pd.DataFrame], t: datetime) -> Path | None:
    rows = [r for r in rows if len(r)]
    if not rows:
        return None
    out = pd.concat(rows, ignore_index=True)
    out.insert(0, "fetched_utc", t.strftime("%Y-%m-%dT%H:%M:%SZ"))
    f = root / RAW / tag / f"{t:%Y-%m}" / f"{t:%Y%m%dT%H%M%SZ}.csv.gz"
    k = 1
    while f.exists():                                   # never overwrite: same second -> suffix
        f = f.with_name(f"{t:%Y%m%dT%H%M%SZ}_{k}.csv.gz"); k += 1
    f.parent.mkdir(parents=True, exist_ok=True)
    out[["fetched_utc", "file", "key", "field", "value", "old"]].to_csv(
        f, index=False, float_format="%.6g", compression={"method": "gzip", "mtime": 0})
    return f


# ------------------------------------------------------------------------------------------------------ L0 capture
def stash(root: Path, sdir: Path) -> int:
    n = 0
    for rel in watched(root):
        dst = sdir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, dst); n += 1
    print(f"vintage stash: {n} watched files")
    return n


def capture(root: Path, sdir: Path, tag: str, t: datetime | None = None) -> Path | None:
    t = t or now_utc()
    rows, nfiles = [], 0
    for rel in watched(root, t):
        cur, old = root / rel, sdir / rel
        if old.exists() and filecmp.cmp(cur, old, shallow=False):
            continue
        try:
            new = read_long(cur, rel)
            if old.exists():
                d = diff(read_long(old, rel), new)
            else:                                        # first sight without stash: recent baseline only
                d = diff(None, new)
                kt = pd.to_datetime(d.key.str.split("|").str[0], utc=True, errors="coerce", format="mixed")
                d = d[kt.isna() | (kt >= pd.Timestamp(t) - pd.Timedelta(days=BASELINE_DAYS))]
        except Exception as ex:                          # a file we cannot read is reported, the others go on
            print(f"vintage: cannot read {rel}: {type(ex).__name__}")
            continue
        if len(d):
            d.insert(0, "file", rel); rows.append(d); nfiles += 1
        old.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cur, old)
    f = write_raw(root, tag, rows, t)
    n = sum(len(r) for r in rows)
    print(f"vintage capture {tag}: {n} new/changed values in {nfiles} files" + (f" -> {f.relative_to(root)}" if f else ""))
    return f


# ------------------------------------------------------------------------------------------------- L2 revised
def revised(fetched: Path, root: Path, days: int = REVISED_DAYS, t: datetime | None = None) -> int:
    """Write the last `days` days of every watched file under `fetched` (an empty folder the collectors filled straight
    from the sources) as the dated revised snapshot. Wide format, same columns as the current file."""
    t = t or now_utc()
    lo = pd.Timestamp(t) - pd.Timedelta(days=days)
    stamp = f"{t:%Y-%m}-01"
    n = 0
    for rel in watched(fetched, t):
        keys = spec_of(rel)
        try:
            if keys == "json_ec":
                lg = read_long(fetched / rel, rel)
                df = lg.pivot(index="key", columns="field", values="value").reset_index().rename(columns={"key": "ts_utc"})
                k0 = "ts_utc"
            else:
                df = pd.read_csv(fetched / rel, dtype=str, keep_default_na=False)
                k0 = keys[0] if keys[0] in df.columns else df.columns[0]
            kt = pd.to_datetime(df[k0], utc=True, errors="coerce", format="mixed")
            df = df[kt >= lo]
        except Exception as ex:
            print(f"revised: cannot read {rel}: {type(ex).__name__}"); continue
        if df.empty:
            continue
        out = root / REVISED / stamp / (rel.rsplit(".json", 1)[0] + ".csv" if rel.endswith(".json") else rel)
        out = out if out.name.endswith(".gz") else out.with_name(out.name + ".gz")
        if out.exists():
            print(f"revised: {out.relative_to(root)} exists, kept (snapshots are never rewritten)"); continue
        out.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(out, index=False, compression={"method": "gzip", "mtime": 0})
        n += 1
    print(f"revised snapshot {stamp}: {n} files, window {lo:%Y-%m-%d} .. {t:%Y-%m-%d}")
    return n


# ----------------------------------------------------------------------------------------------- git backfill
def _git(repo: Path, *a) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True).stdout


def backfill(repo: Path, root: Path, since: str | None = None, max_commits: int = 0) -> int:
    """L0 from the git history of the watched files: each commit that changed a file = one capture at commit time.
    The first version seen of a file keeps only its last BASELINE_DAYS days (older values were final by then)."""
    t = now_utc()
    # all paths in HEAD (ls-tree, not ls-files: the workflow's clone has no checkout, so its index is empty); every
    # year that exists, not only current / previous
    rels = {l for l in _git(repo, "ls-tree", "-r", "--name-only", "HEAD", "--", "data").decode().split("\n") if l}
    rels = sorted(r for r in rels if spec_of(r) is not None and
                  (not any(c.isdigit() for c in Path(r).stem[-4:]) or int(Path(r).stem.split(".")[0][-4:]) >= 2025))
    by_time: dict[str, list[pd.DataFrame]] = {}
    for rel in rels:
        log = _git(repo, "log", "--reverse", "--format=%H %cI", *([f"--since={since}"] if since else []), "--", rel)
        commits = [l.split() for l in log.decode().split("\n") if l]
        if max_commits:
            commits = commits[-max_commits:]
        prev = None
        for sha, when in commits:
            try:
                blob = _git(repo, "show", f"{sha}:{rel}")
            except subprocess.CalledProcessError:
                prev = None; continue                       # deleted in this commit
            try:
                cur = read_long(blob, rel)
            except Exception as ex:
                print(f"backfill: cannot read {rel}@{sha[:7]}: {type(ex).__name__}"); continue
            ct = pd.Timestamp(when).tz_convert("UTC")
            d = diff(prev, cur)
            if prev is None:
                kt = pd.to_datetime(d.key.str.split("|").str[0], utc=True, errors="coerce", format="mixed")
                d = d[kt.isna() | (kt >= ct - pd.Timedelta(days=BASELINE_DAYS))]
            if len(d):
                d.insert(0, "file", rel)
                by_time.setdefault(ct.strftime("%Y-%m-%dT%H:%M:%SZ"), []).append(d)
            prev = cur
        print(f"backfill: {rel}: {len(commits)} commits")
    n = 0
    for ts, rows in sorted(by_time.items()):
        write_raw(root, "git_history", rows, datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc))
        n += sum(len(r) for r in rows)
    print(f"backfill: {n} values in {len(by_time)} captures (run {t:%Y-%m-%d %H:%M} UTC)")
    return n


# ------------------------------------------------------------------------------------------------------ verify
def verify(repo: Path, since: str) -> int:
    """Append-only check on the data repo's history: no commit since `since` may modify, delete or rename a file under
    data/vintage (new files only). Needs commits and trees, not file contents (works on a blob-less clone)."""
    out = _git(repo, "log", f"--since={since}", "--diff-filter=MDR", "--name-status", "--format=commit %h %cI",
               "--", "data/vintage").decode()
    bad = [l for l in out.split("\n") if l and l[0] in "MDR"]
    for l in bad:
        print("::error::vintage file changed or deleted (append-only):", l)
    n = len([l for l in _git(repo, "log", f"--since={since}", "--format=%h", "--", "data/vintage").decode().split()])
    print(f"vintage verify since {since}: {n} commits touching data/vintage, {len(bad)} violations")
    return 1 if bad else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("mode", choices=["stash", "capture", "revised", "backfill", "verify", "list"])
    ap.add_argument("--root", default=os.environ.get("DATA_ROOT", "."))
    ap.add_argument("--stash", default=os.path.join(os.environ.get("RUNNER_TEMP", "/tmp"), "vstash"))
    ap.add_argument("--tag", default="manual")
    ap.add_argument("--fetched", help="revised: folder the collectors filled from the sources")
    ap.add_argument("--days", type=int, default=REVISED_DAYS)
    ap.add_argument("--repo", help="backfill: HPFC-data clone with history")
    ap.add_argument("--since", default=None)
    ap.add_argument("--max-commits", type=int, default=0)
    a = ap.parse_args(argv)
    root = Path(a.root).resolve()
    if a.mode == "stash":
        stash(root, Path(a.stash))
    elif a.mode == "capture":
        capture(root, Path(a.stash), a.tag)
    elif a.mode == "revised":
        revised(Path(a.fetched).resolve(), root, a.days)
    elif a.mode == "backfill":
        backfill(Path(a.repo).resolve(), root, a.since, a.max_commits)
    elif a.mode == "verify":
        return verify(Path(a.repo or root).resolve(), a.since or "8.days")
    else:
        for r in watched(root):
            print(r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
