"""Data-quality check: were the inputs of each forecast run in the data repo before the run read them?
(user, 5 Dec 2026: "a check in the availability timing of the data to be sure it is available before a forecast is made")

The data repo's git history says when each file changed. For every recent issue day I (delivery day D = I + 1) and every
input a run reads from the data repo, the file is read as it was at the last commit before the run's read time and
tested for what the run needs (e.g. all hours of D−2 for actual load). Needs the history of the last few days
(the workflow deepens the shallow checkout; with no history the check says so and passes).

- 07:00 run (the live product): read from the data bundle refreshed at 06:24 Zurich. A missing input is a `timing`
  problem (flagged with options), listing the issue days and when the data did arrive.
- 09:00 / 10:30 / 10:55 shadows: computed after the gate on purpose, so a late arrival is a note only (it says the
  shadow could not have been delivered on time with today's collection, e.g. EXAA before the paid feed).
Inputs the runs fetch themselves at run time (day-ahead prices, Open-Meteo weather) are not read from the data repo and
are not checked here. Public log: names, days and times only, never values.
"""
import csv
import gzip
import io
import subprocess
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


ZH = ZoneInfo("Europe/Zurich")
UTC = timezone.utc
DAYS = 3                       # issue days checked (today and the two before)


def _utc_local(d, h=0):
    return datetime.combine(d, time(h), tzinfo=ZH).astimezone(UTC)


def _end_of_local_day(d):
    """Start of the last hour of local day d, in UTC (the hour a complete day must reach)."""
    return _utc_local(d + timedelta(days=1)) - timedelta(hours=1)


# EEX derivatives exchange holidays (no settlement); extend each year
EEX_HOLIDAYS = {"2026-12-24", "2026-12-25", "2026-12-31", "2027-01-01", "2027-03-26", "2027-03-29", "2027-05-01",
                "2027-12-24", "2027-12-31"}


def _last_weekday(d):
    while d.weekday() >= 5 or str(d) in EEX_HOLIDAYS:
        d -= timedelta(days=1)
    return d


class Repo:
    def __init__(self, root):
        self.root = Path(root)

    def git(self, *a, binary=True):
        r = subprocess.run(["git", "-C", str(self.root), *a], capture_output=True, timeout=300)
        return r.stdout if binary else r.stdout.decode()

    def history_since(self, t):
        """True if the checkout holds commits back to t (a shallow clone may not)."""
        oldest = self.git("log", "--reverse", "--format=%cI", binary=False).split("\n")[0].strip()
        return bool(oldest) and datetime.fromisoformat(oldest) <= t

    def commits(self, paths, since):
        out = self.git("log", "--reverse", f"--since={since.isoformat()}", "--format=%H %cI", "--", *paths,
                       binary=False)
        return [(l.split()[0], datetime.fromisoformat(l.split()[1])) for l in out.split("\n") if l.strip()]

    def last_before(self, paths, t):
        out = self.git("log", "-1", f"--until={t.isoformat()}", "--format=%H", "--", *paths, binary=False).strip()
        return out or None

    def read(self, sha, path):
        b = self.git("show", f"{sha}:{path}")
        if not b:
            return None
        if b.startswith(b"version https://git-lfs"):          # Hugging Face backend: LFS pointer
            r = subprocess.run(["git", "-C", str(self.root), "lfs", "smudge"], input=b, capture_output=True,
                               timeout=300)
            b = r.stdout or None
        return b

    def exists(self, sha, path):
        return subprocess.run(["git", "-C", str(self.root), "cat-file", "-e", f"{sha}:{path}"],
                              capture_output=True).returncode == 0


# ------------------------------------------------------------------------------------------- what each input needs
def last_ts(repo, sha, path, col):
    b = repo.read(sha, path)
    if b is None:
        return None
    best = None
    for r in _rows(b):
        if (r.get(col) or "").strip() not in ("", "nan") and r.get("ts_utc"):
            t = _parse(r["ts_utc"])
            if best is None or t > best:
                best = t
    return best


def _rows(b, gz=False):
    return csv.DictReader(io.StringIO((gzip.decompress(b) if gz else b).decode("utf-8")))


def _parse(s):
    t = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)


def _max_col(b, col, gz=False):
    return max((r[col] for r in _rows(b, gz) if r.get(col)), default="")


def csv_upto(path_fmt, col, need):
    """need(I) -> UTC hour that must have a value; the year file is the one of that hour."""
    def paths(I):
        return [path_fmt.format(year=need(I).year)]

    def ok(repo, sha, I):
        t = last_ts(repo, sha, paths(I)[0], col)
        return t is not None and t >= need(I)
    return paths, ok


def settlements():
    def paths(I):
        return ["data/eex/settlements.csv"]

    def ok(repo, sha, I):
        b = repo.read(sha, "data/eex/settlements.csv")
        if b is None:
            return False
        return _max_col(b, "trade_date") >= \
            str(_last_weekday(I - timedelta(days=1)))
    return paths, ok


def ens_init(day_of):
    """ECMWF ENS 00 UTC run of day_of(I) in the CH region file (all region files come in one commit)."""
    def paths(I):
        return [f"data/weather_fc/history_ens/regions/CH/{day_of(I):%Y-%m}.csv.gz"]

    def ok(repo, sha, I):
        b = repo.read(sha, paths(I)[0])
        if b is None:
            return False
        return _max_col(b, "init_utc", gz=True) >= \
            f"{day_of(I)} 00:00"
    return paths, ok


def m1_morning():
    def paths(I):
        return [f"spot_fc/morning/{I.year}/spot_fc_{I:%Y%m%d}.csv.gz"]

    def ok(repo, sha, I):
        return repo.exists(sha, paths(I)[0])
    return paths, ok


D2_END = lambda I: _end_of_local_day(I - timedelta(days=1))     # last hour of D−2 (= I − 1)
D_END = lambda I: _end_of_local_day(I + timedelta(days=1))      # last hour of D

# (key, label, run, read time on the issue day (Zurich), live?, (paths(I), ok(repo, sha, I)))
INPUTS = [
    *[(f"load_act_{z}", f"actual load {z} of D−2", "07:00", time(6, 24), True,
       csv_upto("data/entsoe/load_%s_{year}.csv" % z, "actual_mw", D2_END)) for z in ("CH", "DE_LU", "FR", "IT_NORTH")],
    ("settlements", "EEX / gas settlements of D−2", "07:00", time(6, 24), True, settlements()),
    ("ens_lead2", "ECMWF ENS 00 UTC run of D−2 (lead 2)", "07:00", time(6, 24), True, ens_init(lambda I: I - timedelta(days=1))),
    ("m1_morning", "M1 morning forecast", "07:00", time(6, 24), True, m1_morning()),
    ("ens_lead1", "ECMWF ENS 00 UTC run of D−1 (lead 1)", "09:00 shadow", time(9, 0), False, ens_init(lambda I: I)),
    *[(f"load_fc_{z}", f"load forecast {z} for D", "10:30 shadow", time(10, 25), False,
       csv_upto("data/entsoe/load_%s_{year}.csv" % z, "forecast_mw", D_END)) for z in ("CH", "DE_LU", "IT_NORTH")],
    ("exaa_AT", "EXAA AT for D", "10:30 shadow", time(10, 25), False,
     csv_upto("data/entsoe/exaa_AT.csv", "price_eur_mwh", D_END)),
    ("ntc_ch", "Swiss border capacities (A61) for D", "10:55 shadow", time(10, 50), False,
     csv_upto("data/entsoe/ntc_ch_{year}.csv", "IT_NORTH>CH", D_END)),
]


def first_arrival(repo, paths, ok, I, upto):
    """First commit time (from I − 2 days to `upto`) at which the input was complete, or None."""
    for sha, t in repo.commits(paths, _utc_local(I - timedelta(days=2))):
        if t > upto:
            break
        if ok(repo, sha, I):
            return t
    return None


def timing_checks(data_root, now):
    """[(kind, key, label, file, summary)] problems and [str] notes."""
    repo = Repo(Path(data_root).parent if Path(data_root).name == "data" else data_root)
    today = now.astimezone(ZH).date()
    days = [today - timedelta(days=k) for k in range(DAYS - 1, -1, -1)]
    since = _utc_local(days[0] - timedelta(days=2))
    if not repo.history_since(since):
        return [], [f"timing check skipped: data repo history does not reach {since:%Y-%m-%d %H:%M} UTC"]
    probs, notes = [], []
    for key, label, run, rt, live, (paths, ok) in INPUTS:
        late = []
        for I in days:
            read = datetime.combine(I, rt, tzinfo=ZH)
            if read > now:
                continue
            sha = repo.last_before(paths(I), read)
            try:
                good = sha is not None and ok(repo, sha, I)
            except (ValueError, KeyError, OSError, EOFError):
                good = False
            if good:
                continue
            got = first_arrival(repo, paths(I), ok, I, now)
            late.append(f"issue {I:%d %b}: " + (f"arrived {got.astimezone(ZH):%d %b %H:%M}" if got
                                                  else "not there yet"))
        if not late:
            continue
        text = f"not in the data repo by {rt:%H:%M} Zurich ({run} run reads it then) on {len(late)} of the last " \
               f"{DAYS} issue days: " + "; ".join(late)
        if live:
            probs.append(("timing", f"{run[:5].replace(':', '')}_{key}", label, paths(days[-1])[0], text))
        else:
            notes.append(f"timing ({run}, computed after the gate): {label} {text}")
    return probs, notes
