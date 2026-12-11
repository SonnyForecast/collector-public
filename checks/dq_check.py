#!/usr/bin/env python3
"""Automated data-quality check with safe fixes for the private HPFC-data repo (workflow data_quality.yml, daily).

Builds on check_series_age.py (same series list, limits and known source gaps) and adds:
1. value checks on hourly series: prices outside the SDAC limits, robust outliers in volumes, unit shifts, frozen
   feeds, duplicate timestamps, timestamps off the 15-min grid (newest data only: the last 7 days); time zones
   (dq_time.py: UTC offsets, DST days, hour shifts against solar noon and a second copy, SDAC delivery days);
   run-input timing (dq_timing.py: was each input in the repo before the 07:00 run read it; shadows as notes);
2. safe fixes (rule decided by the user, 2 Dec 2026; see dq_rules.py): a stale series or a short hole whose collector
   is known gets that collector's workflow re-run (re-fetch from the original source), at most MAX_ATTEMPTS times;
   nothing in stored history is ever changed by this job;
3. a fix log with before / after records, a per-series status for forecast code (ok / blocked), and a report of every
   problem that needs the user, each with options to resolve it. A daily Claude review reads the report and asks the
   user in the project.

Outputs (in the private repo, written by the workflow): quality/dq_report.json, quality/dq_status.json,
quality/dq_state.json, quality/dq_fixlog.csv. This repository and its logs are public: the printed summary holds
series names, timestamps and counts only, never values.

    python3 dq_check.py [--now 2026-12-02T10:20] [--fix] [--out DIR]
      --fix   dispatch the re-fetch workflows (needs GH_TOKEN with actions:write on collector-public and `gh`)
"""
import csv
import gzip
import json
import os
import statistics
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_series_age as sa  # noqa: E402
import dq_rules as R  # noqa: E402
import dq_time  # noqa: E402
import dq_timing  # noqa: E402

UTC = timezone.utc
REPO = os.environ.get("COLLECTOR_REPO", "SonnyForecast/collector-public")
FIXLOG_COLS = ["ts_utc", "problem_id", "action", "workflow", "inputs", "before", "after", "result"]


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M") if t else None


def series_name(stem):
    name = stem.split("/")[-1].replace(".csv.gz", "").replace(".csv", "").replace(".json", "").strip("_") or stem
    if "/points/" in stem or "/regions/" in stem:
        name = "/".join(stem.split("/")[-3:-1]) if stem.count("/") >= 3 else name
    return name


def fix_for(path):
    """(workflow, inputs) that re-fetch the file at `path` (relative to data/), or None."""
    for rx, wf, inputs in R.FIXES:
        m = rx.search(path)
        if m:
            g = {k: v for k, v in m.groupdict().items() if v}
            g["part"] = R.EUROPE_PART.get(m.group(1), "") if m.groups() else ""
            return wf, {k: v.format(**g) for k, v in inputs.items()}
    return None


def accepted(pid):
    for prefix, why, when in R.ACCEPTED:
        if pid.startswith(prefix):
            return f"accepted {when}: {why}"
    return None


# ---------------------------------------------------------------------------------------------------- value checks
def read_rows(path, tcol, since):
    """[(ts, {col: float|None})] for rows at or after `since`; header columns. Values never leave this process."""
    if path.endswith(".json"):
        j = json.loads(Path(path).read_text(encoding="utf-8"))
        ts = j.get("unix_seconds") or []
        vals = j.get("price") or j.get("data") or []
        out = []
        for t, v in zip(ts, vals):
            t = datetime.fromtimestamp(t, UTC)
            if t >= since:
                out.append((t, {"price": None if v is None else float(v)}))
        return out, ["price"]
    raw = gzip.open(path, "rb").read() if path.endswith(".gz") else Path(path).read_bytes()
    lines = [x for x in raw.decode("utf-8", errors="replace").splitlines() if x and not x.startswith("#")]
    if not lines:
        return [], []
    head = next(csv.reader([lines[0]]))
    ti = head.index(tcol)
    cols = [c for i, c in enumerate(head) if i != ti]
    out = []
    for row in csv.reader(lines[1:]):
        if len(row) <= ti:
            continue
        t = sa.parse_ts(row[ti])
        if not t or t < since:
            continue
        d = {}
        for i, c in enumerate(head):
            if i == ti:
                continue
            s = row[i].strip() if i < len(row) else ""
            try:
                d[c] = float(s) if s not in ("", "nan", "NaN") else None
            except ValueError:
                d[c] = None
        out.append((t, d))
    return out, cols


def longest_run(xs):
    best, cur, prev = 0, 0, object()
    for x in xs:
        cur = cur + 1 if (x is not None and x != 0 and x == prev) else 1
        prev = x
        best = max(best, cur)
    return best


def value_checks(stem, path, tcol, now):
    """Problems in the newest VALUE_RECENT_D days of one hourly series: list of (kind, key, summary)."""
    rec0 = now - timedelta(days=R.VALUE_RECENT_D)
    rows, cols = read_rows(path, tcol, rec0 - timedelta(days=R.VALUE_BASE_D))
    if not rows:
        return []
    out = []
    recent_ts = [t for t, _ in rows if t >= rec0]
    seen, dup = set(), set()
    for t in recent_ts:
        (dup if t in seen else seen).add(t)
    if dup:
        out.append(("duplicate", min(dup).strftime("%Y-%m-%d"),
                    f"{len(dup)} timestamps stored more than once since {min(dup):%Y-%m-%d %H:%M} UTC"))
    off = [t for t in recent_ts if t.minute % 15 or t.second]
    if off:
        out.append(("misaligned", min(off).strftime("%Y-%m-%d"),
                    f"{len(off)} timestamps off the 15-min grid since {min(off):%Y-%m-%d %H:%M} UTC"))
    # time resolution (user rule, 4 Dec 2026): the step between stored rows must not change (15 / 30 / 60 min)
    def step_mode(ts):
        d = [int((b - a).total_seconds() // 60) for a, b in zip(ts, ts[1:]) if b > a]
        return max(set(d), key=d.count) if d else None
    all_ts = sorted(set(t for t, _ in rows))
    base_ts, rec_ts = [t for t in all_ts if t < rec0], [t for t in all_ts if t >= rec0]
    sb, sr = step_mode(base_ts), step_mode(rec_ts)
    if sb and sr and sb != sr:
        out.append(("resolution", f"step:{sr}", f"rows every {sr} min in the last {R.VALUE_RECENT_D} days, every "
                                                f"{sb} min before (15-min / 30-min / hourly mix-up?)"))
    elif sb:
        odd = [b for a, b in zip(rec_ts, rec_ts[1:]) if 0 < (b - a).total_seconds() / 60 < sb]
        if odd:
            out.append(("resolution", f"mixed:{sb}", f"{len(odd)} rows closer than the usual {sb}-min step since "
                                                     f"{min(odd):%Y-%m-%d %H:%M} UTC"))
    # incomplete hours in 15-min series: rows missing (not NaN), readers then build the hour from 1-3 quarters
    # (Energy-Charts CH 30 Nov 22:00 UTC, input audit 4 Dec 2026)
    if sb == 15:
        per_hour = {}
        for t in rec_ts:
            h = t.replace(minute=0)
            per_hour[h] = per_hour.get(h, 0) + 1
        newest = max(per_hour) if per_hour else None
        part = sorted(h for h, n in per_hour.items() if n < 4 and h != newest and h >= rec0)   # first hour of the window is cut
        if part:
            out.append(("resolution", "quarters", f"{len(part)} hour(s) with only 1-3 of 4 quarter-hours stored, "
                                                  f"first {part[0]:%Y-%m-%d %H:%M} UTC"))
    # actual vs day-ahead forecast load (CH actual 2.6-6 GW vs ~8 GW forecast on many Nov 2026 days, source error
    # after the 15-min switch; input audit 4 Dec 2026)
    if "actual_mw" in cols and "forecast_mw" in cols:
        bad = [t for t, d in rows if t >= rec0 and d.get("actual_mw") is not None and d.get("forecast_mw")
               and not (R.LOAD_RATIO[0] <= d["actual_mw"] / d["forecast_mw"] <= R.LOAD_RATIO[1])]
        if len(bad) >= R.LOAD_RATIO_HOURS:
            out.append(("load_ratio", "actual_vs_forecast",
                        f"{len(bad)} hours in the last {R.VALUE_RECENT_D} days with actual load outside "
                        f"{R.LOAD_RATIO[0]:.2f}-{R.LOAD_RATIO[1]:.2f} x the day-ahead forecast, first "
                        f"{min(bad):%Y-%m-%d %H:%M} UTC"))
    vol = [c for c in cols if not (R.PRICE_COL.search(c) or c == "price")]
    zone = sum(statistics.fmean(abs(d[c]) for t, d in rows if t < rec0 and d.get(c) is not None)
               for c in vol if any(t < rec0 and d.get(c) is not None for t, d in rows))
    floor = R.ZONE_SHARE * zone
    for c in cols:
        base = [d[c] for t, d in rows if t < rec0 and d.get(c) is not None]
        rec = [(t, d[c]) for t, d in rows if t >= rec0 and d.get(c) is not None]
        if not rec:
            continue
        vals = [v for _, v in rec]
        if R.PRICE_COL.search(c) or c == "price":
            bad = [t for t, v in rec if v < R.PRICE_MIN or v > R.PRICE_MAX]
            if bad:
                out.append(("bounds", f"{c}:{min(bad):%Y-%m-%d}",
                            f"{c}: {len(bad)} hours outside the SDAC limits ({R.PRICE_MIN:.0f} / {R.PRICE_MAX:.0f} "
                            f"EUR/MWh) since {min(bad):%Y-%m-%d %H:%M} UTC"))
            continue
        if not R.NEG_OK.search(c):
            neg = [t for t, v in rec if v < -1]
            if neg:
                out.append(("bounds", f"{c}:{min(neg):%Y-%m-%d}",
                            f"{c}: {len(neg)} negative values since {min(neg):%Y-%m-%d %H:%M} UTC"))
        if len(base) < 7 * 24:
            continue
        mb, mr = statistics.fmean(abs(x) for x in base), statistics.fmean(abs(x) for x in vals)
        if max(mb, mr) > floor and mr > 0 and mb > 0 and (mr / mb > R.UNIT_RATIO or mb / mr > R.UNIT_RATIO):
            out.append(("unit_shift", c, f"{c}: level of the last {R.VALUE_RECENT_D} days differs from the "
                                         f"{R.VALUE_BASE_D} days before by a factor {max(mr / mb, mb / mr):.0f}"))
            continue
        lo, hi_ = min(base), max(base)
        span = hi_ - lo
        if span > 0:
            hi = [t for t, v in rec if (v > hi_ + R.OUT_K * span or v < lo - R.OUT_K * span)
                  and abs(v) > floor]      # small relative to the zone (user, 2 Dec)
            if hi:
                out.append(("outlier", c, f"{c}: {len(hi)} values far outside the range of the {R.VALUE_BASE_D} days "
                                          f"before, first {min(hi):%Y-%m-%d %H:%M} UTC"))
        # isolated jump of ~2x (30-min) / ~4x (15-min) over the hours before: sub-hourly values summed instead of
        # averaged, or energy stored as power (SE_1 / SE_2 load, 3 Dec 2026)
        if R.SPIKE_COLS.search(c):
            seq = [(t, d.get(c)) for t, d in rows if d.get(c) is not None]
            idx = {t: i for i, (t, _) in enumerate(seq)}
            jumps = []
            for t, v in rec:
                i = idx[t]
                prev = [x for _, x in seq[max(0, i - 6):i]]
                if len(prev) < 3:
                    continue
                ref = statistics.median(prev)
                if i + 1 >= len(seq):   # newest hour: "isolated" needs the next hour (a morning ramp at the file
                    continue            # end looked like a 2x jump, IT_CSUD 10 Dec 2026 07:00 UTC)
                nxt = seq[i + 1][1]
                if ref > floor and R.SPIKE_LO <= v / ref <= R.SPIKE_HI and nxt < v / R.SPIKE_LO:
                    jumps.append((t, v / ref))
            if jumps:
                t0, r0 = jumps[0]
                out.append(("resolution", f"spike:{c}", f"{c}: {len(jumps)} isolated hour(s) {r0:.1f}x the hours "
                                                        f"before, first {t0:%Y-%m-%d %H:%M} UTC (quarter-hours summed "
                                                        f"instead of averaged, or energy stored as power?)"))
        if longest_run(vals) >= R.FLAT_RUN and longest_run(base) < R.FLAT_RUN:
            out.append(("flat", c, f"{c}: the same value repeated {longest_run(vals)} times in a row in the last "
                                   f"{R.VALUE_RECENT_D} days (frozen feed?)"))
    # time zones (user, 4 Dec 2026): UTC offsets, DST days, hour shifts, SDAC delivery days (checks/dq_time.py)
    rel = Path(path).relative_to(sa.DATA).as_posix() if Path(path).is_absolute() else str(path)
    out += dq_time.time_checks(path, tcol, rel, rows, cols, sa.DATA, rec0 - timedelta(days=R.VALUE_BASE_D))
    return out


# ---------------------------------------------------------------------------------------------------- scan
def scan(now):
    """Current problems {id: item}, notes [str], per-series info {stem: {...}}."""
    items, notes, info, checked = {}, [], {}, set()

    def add(pid, kind, label, stem, rel, summary, auto=None, **kw):
        why = accepted(pid)
        if why:
            notes.append(f"{label}: {series_name(stem)} {kind} ({why})")
            return
        items[pid] = dict(id=pid, kind=kind, label=label, series=stem, file=rel, summary=summary,
                          fix=auto, **kw)

    for label, pattern, tcol, vcol, lag_h, gap_h, window_d in sa.SERIES:
        files = sa.newest_files(pattern)
        if not files:
            add(f"missing:{pattern}", "unreadable", label, pattern, pattern, f"no file matches data/{pattern}")
            continue
        for fstem, path in files.items():
            stem = fstem + (f"#{vcol}" if vcol else "")      # load_*.csv holds two series (forecast, actual)
            rel = Path(path).relative_to(sa.DATA).as_posix()
            name = "newest snapshot" if fstem in sa.SINGLE else series_name(fstem)
            auto = fix_for(rel)
            try:
                last, recent = sa.timestamps(path, tcol, vcol, now - timedelta(days=window_d or 0))
            except (OSError, KeyError, ValueError, EOFError) as e:
                add(f"unreadable:{stem}", "unreadable", label, stem, rel, f"file not readable ({type(e).__name__})")
                continue
            holes = []
            if gap_h and len(recent) > 1:
                holes = [(a, b) for a, b in zip(recent, recent[1:]) if (b - a).total_seconds() / 3600 > gap_h]
            info[stem] = dict(last=iso(last), holes=len([h for h in holes if not sa.known(name, *h)]))
            if last is None:
                add(f"stale:{stem}", "stale", label, stem, rel, "no rows with a value", auto)
                continue
            age = (now - last).total_seconds() / 3600
            if age > lag_h:
                why = sa.known(name, last)
                if why:
                    notes.append(f"{label}: {name} stale since {last:%Y-%m-%d} (known: {why})")
                else:
                    add(f"stale:{stem}", "stale", label, stem, rel,
                        f"last value {last:%Y-%m-%d %H:%M} UTC, {age / 24:.1f} days old (limit {lag_h / 24:.1f} days)",
                        auto, last=iso(last))
            open_ = [(a, b) for a, b in holes if not sa.known(name, a, b)]
            for kind, hs in (("hole", [h for h in open_ if (h[1] - h[0]).total_seconds() / 3600 <= R.LONG_GAP_H]),
                             ("long_gap", [h for h in open_ if (h[1] - h[0]).total_seconds() / 3600 > R.LONG_GAP_H])):
                if not hs:
                    continue
                a, b = max(hs, key=lambda x: x[1] - x[0])
                add(f"{kind}:{stem}", kind, label, stem, rel,
                    f"{len(hs)} hole(s) > {gap_h} h in the last {window_d} days, first from "
                    f"{hs[0][0]:%Y-%m-%d %H:%M} UTC, longest {a:%Y-%m-%d %H:%M} to {b:%Y-%m-%d %H:%M} UTC "
                    f"({(b - a).total_seconds() / 3600:.0f} h)",
                    auto if kind == "hole" else None, window=[iso(hs[0][0]), iso(b)])
            if gap_h and tcol in ("ts_utc", "unix_seconds") and path not in checked:
                checked.add(path)
                try:
                    grouped = {}
                    for kind, key, summary in value_checks(stem, path, tcol, now):
                        grouped.setdefault(kind, []).append(summary)
                    for kind, sums in grouped.items():
                        add(f"{kind}:{fstem}", kind, label, fstem, rel, "; ".join(sums))
                except (OSError, ValueError, EOFError) as e:
                    add(f"unreadable:{stem}", "unreadable", label, stem, rel, f"value check failed ({type(e).__name__})")
    # input timing against the forecast runs (user, 5 Dec 2026)
    try:
        tprobs, tnotes = dq_timing.timing_checks(sa.ROOT, now)
        notes += tnotes
        for kind, key, label, rel, summary in tprobs:
            add(f"{kind}:{key}", kind, f"run input timing: {label}", key, rel, summary)
    except Exception as e:                                         # never let this check stop the others
        notes.append(f"timing check failed ({type(e).__name__})")
    return items, notes, info


# ---------------------------------------------------------------------------------------------------- fixes
def gh(*args):
    return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60)


def busy(wf):
    """True if the workflow has a queued or running run (never dispatch on top of it)."""
    for st in ("in_progress", "queued"):
        r = gh("api", f"repos/{REPO}/actions/workflows/{wf}/runs?status={st}&per_page=1", "--jq", ".total_count")
        if r.returncode != 0 or r.stdout.strip() not in ("0", ""):
            return True
    return False


def dispatch(wf, inputs):
    args = ["workflow", "run", wf, "-R", REPO]
    for k, v in inputs.items():
        args += ["-f", f"{k}={v}"]
    r = gh(*args)
    return r.returncode == 0, (r.stderr or r.stdout).strip()[:120]


def plan(items, state, now, info):
    """Decide per problem: auto-fix (dispatch), flag to the user, or wait. Updates `state` in place.
    Returns (dispatches {(wf, inputs_json): [ids]}, fixlog rows for problems that cleared)."""
    log = []
    # problems that cleared since the last run: log fixes with before / after
    for pid, st in list(state.items()):
        if pid in items:
            continue
        if st.get("attempts"):
            log.append([iso(now), pid, "fixed", st.get("workflow", ""), st.get("inputs", ""),
                        json.dumps(st.get("before", {})), json.dumps(info.get(st.get("series"), {})), "cleared"])
        del state[pid]
    todo = {}
    for pid, it in items.items():
        st = state.setdefault(pid, {"first_seen": iso(now), "attempts": 0, "series": it["series"]})
        it["first_seen"], it["attempts"] = st["first_seen"], st["attempts"]
        if it.get("fix") and it["kind"] in ("stale", "hole"):
            if st["attempts"] >= R.MAX_ATTEMPTS:
                it["status"], it["kind_detail"] = "flagged", "fix_failed"
                continue
            last = st.get("last_dispatch")
            if last and now - datetime.fromisoformat(last).replace(tzinfo=UTC) < timedelta(hours=20):
                it["status"] = "auto_fixing"
                continue
            wf, inputs = it["fix"]
            todo.setdefault((wf, json.dumps(inputs, sort_keys=True)), []).append(pid)
            it["status"] = "auto_fixing"
        else:
            it["status"] = "flagged"
    return todo, log


def merge_by_workflow(todo):
    """One dispatch per workflow per run: GitHub keeps only one pending run per concurrency group and cancels the
    rest (4 Dec 2026: rivers_europe.yml dispatched 3 times in one run). Inputs of the same key are joined into a
    space-separated list (every collector input used in FIXES accepts lists: zones, years, parts, europe_parts, sets);
    the re-fetch may cover a little more than needed (zones x parts), never less."""
    merged = {}
    for (wf, inp), pids in todo.items():
        m = merged.setdefault(wf, ({}, []))
        for k, v in json.loads(inp).items():
            vals = m[0].setdefault(k, [])
            for x in str(v).split():
                if x not in vals:
                    vals.append(x)
        m[1].extend(pids)
    return {(wf, json.dumps({k: " ".join(v) for k, v in d.items()}, sort_keys=True)): pids
            for wf, (d, pids) in merged.items()}


def run_fixes(todo, items, state, now, do_fix):
    log, n = [], 0
    todo = merge_by_workflow(todo)
    for (wf, inp), pids in sorted(todo.items()):
        inputs = json.loads(inp)
        if n >= R.MAX_DISPATCH_PER_RUN:
            result = "deferred (dispatch cap)"
        elif not do_fix:
            result = "dry run"
        elif busy(wf):
            result = "deferred (workflow busy)"
        else:
            ok, msg = dispatch(wf, inputs)
            result = "dispatched" if ok else f"dispatch failed: {msg}"
            n += 1
            if ok:
                for pid in pids:
                    st = state[pid]
                    st["attempts"] += 1
                    st["last_dispatch"] = iso(now)
                    st["workflow"], st["inputs"] = wf, inp
                    st["before"] = {k: items[pid].get(k) for k in ("summary", "last", "window")
                                    if items[pid].get(k)}
                    items[pid]["attempts"] = st["attempts"]
        for pid in pids:
            log.append([iso(now), pid, "re-fetch", wf, inp, json.dumps(state[pid].get("before", {})), "", result])
    return log


# ---------------------------------------------------------------------------------------------------- outputs
def options_for(it):
    kind = it.get("kind_detail") or it["kind"]
    opts = R.OPTIONS.get(kind, R.OPTIONS["stale"])
    return [{"option": o.lstrip("* "), "consequence": c, "recommended": o.startswith("*")} for o, c in opts]


def write_outputs(out, now, items, notes, info, state, log):
    out.mkdir(parents=True, exist_ok=True)
    flagged = [it for it in items.values() if it["status"] == "flagged"]
    for it in items.values():
        it.pop("fix", None)
        if it["status"] == "flagged":
            it["options"] = options_for(it)
    report = {"generated_utc": iso(now), "rule": "safe fixes only, flag the rest (user, 2 Dec 2026)",
              "counts": {"flagged": len(flagged),
                         "auto_fixing": sum(it["status"] == "auto_fixing" for it in items.values()),
                         "notes": len(notes)},
              "problems": sorted(items.values(), key=lambda x: (x["status"] != "flagged", x["id"])),
              "notes": notes}
    (out / "dq_report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    blocked = {it["series"] for it in items.values() if it["kind"] in
               ("stale", "unreadable", "bounds", "unit_shift", "misaligned", "resolution", "load_ratio",
                "timezone")}
    status = {"generated_utc": iso(now),
              "series": {s: {"status": "blocked" if s in blocked else "ok", **v} for s, v in sorted(info.items())}}
    (out / "dq_status.json").write_text(json.dumps(status, indent=1) + "\n", encoding="utf-8")
    # e-mail (red run) only once per flag: a flag already reported in an earlier run stays in the report but turns
    # the run red no more (user, 11 Dec 2026: repeated failure e-mails for flags waiting on the user)
    new_flags = []
    for it in flagged:
        st = state.get(it["id"])
        if st is not None and not st.get("flag_notified"):
            st["flag_notified"] = iso(now)
            new_flags.append(it)
    (out / "dq_state.json").write_text(json.dumps(state, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    fl = out / "dq_fixlog.csv"
    new = not fl.exists()
    with fl.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(FIXLOG_COLS)
        w.writerows(log)
    return flagged, new_flags


def main(argv):
    now = (datetime.fromisoformat(argv[argv.index("--now") + 1]).replace(tzinfo=UTC) if "--now" in argv
           else datetime.now(UTC).replace(second=0, microsecond=0))
    out = Path(argv[argv.index("--out") + 1]) if "--out" in argv else sa.ROOT / "quality"
    sp = out / "dq_state.json"
    state = json.loads(sp.read_text()) if sp.exists() else {}
    items, notes, info = scan(now)
    todo, log = plan(items, state, now, info)
    log += run_fixes(todo, items, state, now, "--fix" in argv)
    flagged, new_flags = write_outputs(out, now, items, notes, info, state, log)
    # public log: names, kinds, counts, timestamps only
    for it in sorted(items.values(), key=lambda x: x["id"]):
        tag = "FLAG   " if it["status"] == "flagged" else "FIXING "
        print(f"{tag} {it.get('kind_detail') or it['kind']:10s} {it['series']}  ({it['first_seen']}, "
              f"attempts {it['attempts']})")
    for r in log:
        print(f"LOG     {r[2]:8s} {r[1]}  {r[3]} {r[7]}")
    print(f"{len(flagged)} flagged ({len(new_flags)} new), {len(items) - len(flagged)} being fixed, {len(notes)} notes")
    if flagged and not new_flags:
        print("::warning::flags already reported, still waiting for review: see quality/dq_report.json")
    return 1 if new_flags else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
