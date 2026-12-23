#!/usr/bin/env python3
"""Collector service for an always-on Raspberry Pi at home (23 Dec 2026). GitHub Actions stays the backup.

It runs the collectors of this repo at the times in jobs.py, each in its own local folder, and uploads only the rows
that are new or changed, each with the time it was fetched, to a separate PRIVATE Hugging Face dataset:

    rows/<job>/<yyyy-mm-dd>/<HHMMSS>Z/<same path as in the main dataset>.csv.gz     (first column: fetched_utc)
    status/pi.json                                                                  (heartbeat, at least hourly)

- No conflicts: the Pi never writes to the main dataset, and every file name is new (UTC time), so nothing is ever
  overwritten. When both the Pi and GitHub have a value, the earliest fetched_utc / first_seen counts.
- No loss: files wait in spool/ on the Pi until an upload is confirmed, so an internet or power cut only delays them.
- No false times: fetched_utc is taken after the collector finished, and nothing is collected until the clock is
  synchronised (after a power cut a Pi can start with an old clock, which would make data look earlier than it was).
- Limits: uploads are bundled into one commit every 5 minutes at most; an ENTSO-E rate-limit answer pauses all
  ENTSO-E jobs for 15 minutes.

    pi_collect.py run                 the service
    pi_collect.py once [job ...]      run the jobs now, whatever the time (no upload), and print what was captured
    pi_collect.py upload              upload what is waiting
    pi_collect.py check               check clock, tokens and write access
Environment: HF_TOKEN, ENTSOE_TOKEN, JAO_TOKEN (a job without its token is skipped), PI_HOME (default ~/hpfc-pi),
PI_HF_REPO. Logs: names, counts and times only, never values or tokens.
"""
import csv
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from jobs import JOBS  # noqa: E402

UTC = timezone.utc
ZH = ZoneInfo("Europe/Zurich")
HOME = Path(os.environ.get("PI_HOME", Path.home() / "hpfc-pi"))
ROOTS, SPOOL, STATE, TMP = HOME / "roots", HOME / "spool", HOME / "state", HOME / "tmp"
REPO = os.environ.get("PI_HF_REPO", "SonnyCrockettWeather/hpfc-pi")
UPLOAD_EVERY = 300          # seconds between two commits
HEARTBEAT = 3600            # seconds between two heartbeats when there is nothing to upload
MAX_FILES = 200             # files per commit
TOKENS = ("ENTSOE_TOKEN", "JAO_TOKEN", "HF_TOKEN")

last = {}                   # job -> result of its last check, for the heartbeat
entsoe_pause = [0.0]        # no ENTSO-E job before this time (time.time())
spool_lock = threading.Lock()


def log(*a):
    print(datetime.now(ZH).strftime("%H:%M:%S"), *a, flush=True)


def clock_ok():
    """True when the system clock is synchronised with the internet."""
    r = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], capture_output=True, text=True)
    return r.stdout.strip() == "yes"


def minutes(hm):
    h, m = map(int, hm.split(":"))
    return 60 * h + m


def slot(job, now):
    """The check time (Zurich, whole minute) that `now` belongs to, or None when no check is due this minute."""
    m = 60 * now.hour + now.minute
    for a, b in job["windows"]:
        if minutes(a) <= m <= minutes(b) and (m - minutes(a)) % job["every"] == 0:
            return now.strftime("%Y-%m-%d %H:%M")
    return None


# ------------------------------------------------------------------------------------------------ capture
def read_table(path):
    raw = path.read_bytes()
    if path.suffix == ".gz":
        raw = gzip.decompress(raw)
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8"))))
    return (rows[0], rows[1:]) if rows else ([], [])


NUMBER = re.compile(r"-?(0|[1-9]\d*)(\.\d+)?")


def norm(v):
    """A number as text with 4 decimals: some collectors rewrite stored rows as 64.0 / 64.0000 / 47.14809523 / 47.1481,
    which is no new value. Changes below 0.0001 are therefore not captured. Other text stays as it is."""
    return f"{float(v):.4f}" if NUMBER.fullmatch(v) else v


def capture(name, root, fetched):
    """Write the rows of `root` that are new or changed since the last check to the spool. Returns their number."""
    STATE.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(STATE / f"{name}.db", timeout=60)
    db.execute("create table if not exists files (path text primary key, digest blob)")
    db.execute("create table if not exists rows (path text, h blob, primary key (path, h)) without rowid")
    total, out = 0, []
    for f in sorted(p for p in root.rglob("*") if p.is_file()):
        rel = f.relative_to(root).as_posix()
        if not rel.endswith((".csv", ".csv.gz")):
            continue
        head, rows = read_table(f)
        digest = hashlib.blake2b(repr((head, rows)).encode(), digest_size=16).digest()
        if db.execute("select 1 from files where path=? and digest=?", (rel, digest)).fetchone():
            continue
        # compared with the previous version of the file, so a value that changes back is captured again; a row is
        # identified by its filled columns, so an added empty column changes nothing
        prev = {h for (h,) in db.execute("select h from rows where path=?", (rel,))}
        new, cur = [], set()
        for r in rows:
            h = hashlib.blake2b("\x1f".join(f"{c}={norm(v)}" for c, v in sorted(zip(head, r)) if v != "").encode(),
                                digest_size=12).digest()
            if h not in prev and h not in cur:
                new.append(r)
            cur.add(h)
        db.executemany("delete from rows where path=? and h=?", [(rel, h) for h in prev - cur])
        db.executemany("insert into rows values (?, ?)", [(rel, h) for h in cur - prev])
        db.execute("insert or replace into files values (?, ?)", (rel, digest))
        if new:
            out.append((rel, head, new))
            total += len(new)
    if out:
        stamp = fetched.strftime("%Y-%m-%dT%H:%M:%SZ")
        tmp = TMP / f"{name}-{time.time_ns()}"
        for rel, head, new in out:
            p = tmp / (rel if rel.endswith(".gz") else rel + ".gz")
            p.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(p, "wt", newline="", encoding="utf-8") as g:
                w = csv.writer(g, lineterminator="\n")
                w.writerow(["fetched_utc"] + head)
                w.writerows([stamp] + r for r in new)
        for p in tmp.rglob("*"):                         # on disk before it counts as captured (power cuts)
            fd = os.open(p, os.O_RDONLY)
            os.fsync(fd)
            os.close(fd)
        dest = SPOOL / "rows" / name / fetched.strftime("%Y-%m-%d") / fetched.strftime("%H%M%SZ")
        with spool_lock:
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.rename(tmp, dest)
        fd = os.open(dest.parent, os.O_RDONLY)
        os.fsync(fd)
        os.close(fd)
    db.commit()                 # last: after a crash rows are captured twice at worst, never lost
    db.close()
    return total


# ------------------------------------------------------------------------------------------------ jobs
def missing(job):
    return [t for t in job["needs"] if not os.environ.get(t, "").strip()]


def run_job(job):
    name = job["name"]
    root = ROOTS / name
    root.mkdir(parents=True, exist_ok=True)
    STATE.mkdir(parents=True, exist_ok=True)
    now = datetime.now(ZH)
    fill = {"today": now.date().isoformat(), "tomorrow": (now.date() + timedelta(days=1)).isoformat(),
            "month": now.strftime("%Y-%m"), "state": str(STATE / f"{name}.json")}
    cmd = [sys.executable, str(HERE.parent / "collectors" / job["script"])] + [a.format(**fill) for a in job["args"]]
    env = {k: v for k, v in os.environ.items() if k not in TOKENS or k in job["needs"]}
    env["DATA_ROOT"] = str(root)
    p = subprocess.Popen(cmd, cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         errors="replace", start_new_session=True)
    try:
        out, _ = p.communicate(timeout=60 * job["timeout"])
        rc = p.returncode
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        out, _ = p.communicate()
        rc = "timeout"
    if "ENTSOE_TOKEN" in job["needs"] and "429" in out:
        entsoe_pause[0] = time.time() + 900
        log("ENTSO-E rate limit: ENTSO-E jobs pause for 15 minutes")
    fetched = datetime.now(UTC)
    try:
        n = capture(name, root, fetched)
    except Exception as ex:
        n, rc = 0, f"capture failed: {type(ex).__name__}: {str(ex)[:120]}"
    ok = rc == 0
    e = last.setdefault(name, {})
    e.update(last_run=fetched.strftime("%Y-%m-%dT%H:%M:%SZ"), ok=ok)
    if ok:
        e["last_ok"] = e["last_run"]
    if n:
        e.update(last_new=e["last_run"], last_rows=n)
    if n or not ok:
        log(f"{name}: {n} new rows" + ("" if ok else f", FAILED ({rc})"))
    if not ok:
        for line in out.strip().splitlines()[-4:]:
            for t in TOKENS:
                if os.environ.get(t):
                    line = line.replace(os.environ[t], "***")
            log("   ", line[:200])
    return n, rc


# ------------------------------------------------------------------------------------------------ upload
def waiting():
    return sorted(p for p in SPOOL.rglob("*") if p.is_file()) if SPOOL.exists() else []


def status(n_waiting):
    try:
        temp = int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000
    except (OSError, ValueError):
        temp = None
    code = subprocess.run(["git", "-C", str(HERE), "rev-parse", "--short", "HEAD"], capture_output=True, text=True)
    return {"time_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "code": code.stdout.strip(),
            "waiting_files": n_waiting, "disk_free_gb": round(shutil.disk_usage(HOME).free / 1e9, 1),
            "cpu_temp_c": temp, "skipped_no_token": [j["name"] for j in JOBS if missing(j)], "jobs": last}


def upload(heartbeat_only=False):
    """One commit with everything that waits (up to MAX_FILES) and the heartbeat. Files leave the Pi's disk only after
    the commit is confirmed; repeating a commit writes the same files again, so a lost answer does no harm."""
    from huggingface_hub import CommitOperationAdd, HfApi
    with spool_lock:
        files = waiting()
    batch = [] if heartbeat_only else files[:MAX_FILES]
    ops = [CommitOperationAdd(p.relative_to(SPOOL).as_posix(), p.read_bytes()) for p in batch]
    ops.append(CommitOperationAdd("status/pi.json", json.dumps(status(len(files) - len(batch)), indent=1).encode()))
    HfApi(token=os.environ["HF_TOKEN"]).create_commit(REPO, ops, repo_type="dataset",
                                                      commit_message=f"pi: {len(batch)} files")
    for p in batch:
        p.unlink(missing_ok=True)
    for d in sorted((d for d in SPOOL.rglob("*") if d.is_dir()), reverse=True):
        try:
            if time.time() - d.stat().st_mtime > 60:
                d.rmdir()
        except OSError:
            pass
    if batch:
        log(f"uploaded {len(batch)} files, {len(files) - len(batch)} waiting")
    return len(files) - len(batch)


def uploader(stop):
    wait, done = UPLOAD_EVERY, 0.0
    while not stop.wait(10 if not done else wait):
        if not waiting() and time.time() - done < HEARTBEAT:
            continue
        try:
            left = upload()
            wait, done = (30 if left else UPLOAD_EVERY), time.time()
        except Exception as ex:
            wait, done = min(1800, max(UPLOAD_EVERY, wait * 2)), done or 1.0
            log(f"upload failed ({type(ex).__name__}: {str(ex)[:120]}), {len(waiting())} files wait on the Pi, "
                f"next try in {wait // 60} min")


# ------------------------------------------------------------------------------------------------ service
def update_code():
    """Once a day: take the merged code of the main branch. True when it changed (the service then restarts)."""
    def git(*a):
        return subprocess.run(["git", "-C", str(HERE.parent), *a], capture_output=True, text=True, timeout=300)
    try:
        old = git("rev-parse", "HEAD").stdout
        r = git("pull", "-q", "--ff-only")
        if r.returncode:
            log("code update failed (kept the current version)")
        return git("rev-parse", "HEAD").stdout != old
    except subprocess.TimeoutExpired:
        log("code update timed out (kept the current version)")
        return False


def run():
    shutil.rmtree(TMP, ignore_errors=True)
    for j in JOBS:
        if missing(j):
            log(f"{j['name']}: skipped, no {', '.join(missing(j))}")
    if not clock_ok():
        log("waiting for the clock to synchronise")
        while not clock_ok():
            time.sleep(5)
    log(f"started, {len(waiting())} files waiting for upload")
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    threading.Thread(target=uploader, args=(stop,), daemon=True).start()
    done, running, updated = {}, {}, datetime.now(ZH).date()
    with ThreadPoolExecutor(len(JOBS)) as pool:
        while not stop.wait(2):
            now = datetime.now(ZH)
            for j in JOBS:
                name, s = j["name"], slot(j, now)
                if s is None or done.get(name) == s or missing(j):
                    continue
                if name in running and not running[name].done():
                    continue                             # the previous check is still busy: try again in 2 s
                if "ENTSOE_TOKEN" in j["needs"] and time.time() < entsoe_pause[0]:
                    continue
                done[name] = s
                running[name] = pool.submit(run_job, j)
            if now.hour == 3 and now.date() != updated and all(f.done() for f in running.values()):
                updated = now.date()
                if update_code():
                    log("new code: restarting")
                    stop.set()


def once(names):
    unknown = set(names) - {j["name"] for j in JOBS}
    if unknown:
        sys.exit(f"unknown jobs {sorted(unknown)}")
    todo = []
    for j in JOBS:
        if names and j["name"] not in names:
            continue
        if missing(j):
            print(f"{j['name']}: skipped, no {', '.join(missing(j))}")
        else:
            todo.append(j)

    def timed(j):
        t = time.time()
        n, rc = run_job(j)
        print(f"{j['name']}: {'ok' if rc == 0 else rc}, {n} new rows, {time.time() - t:.0f} s", flush=True)
        return rc != 0
    with ThreadPoolExecutor(len(todo) or 1) as pool:      # all at once, as in the service
        bad = sum(pool.map(timed, todo))
    return 1 if bad else 0


def check():
    from huggingface_hub import HfApi
    good = True
    c = clock_ok()
    print("clock:        ", "ok" if c else "not synchronised yet (the service waits for it)")
    for t in ("ENTSOE_TOKEN", "JAO_TOKEN"):
        jobs = [j["name"] for j in JOBS if t in j["needs"]]
        print(f"{t + ':':14}", "set" if os.environ.get(t) else f"missing, skipped: {', '.join(jobs)}")
    try:
        info = HfApi(token=os.environ.get("HF_TOKEN") or False).dataset_info(REPO)
        if not info.private:
            print("Hugging Face:  FAILED, the dataset is public: stop and make it private"); return 1
        upload(heartbeat_only=True)
        print("Hugging Face:  ok, test upload worked")
    except Exception as ex:
        good = False
        print(f"Hugging Face:  FAILED ({type(ex).__name__}). Check that the token can write to {REPO}")
    return 0 if good else 1


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "run":
        run()
    elif mode == "once":
        sys.exit(once(sys.argv[2:]))
    elif mode == "upload":
        upload()
    elif mode == "check":
        sys.exit(check())
    else:
        sys.exit(__doc__)
