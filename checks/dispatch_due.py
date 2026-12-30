#!/usr/bin/env python3
"""Start every scheduled collector whose cron fire was missed or is still waiting (4 Dec 2026).

GitHub cron is unreliable for this repo: 27 Nov - 4 Dec 2026 scheduled runs started a median ~9 h late and many fires
never came (data_quality / jao_core / ida 1 of 8, rte 4 of 122). workflow_dispatch starts at once. This script is run
by dispatch_due.yml, which an external scheduler dispatches several times a day; its own GitHub cron is
only a backup tick.

For each workflow in .github/workflows with a `schedule`, it finds the latest cron fire <= now (UTC, the workflow's
own crons, so the table below never drifts from them). If no run of that workflow was created since that fire
(any event: a late cron run, a manual or data-quality dispatch all count) and none is queued or running, it
dispatches it once with the inputs below. Fires older than MAX_AGE_H are ignored (the next fire covers them).

    python3 checks/dispatch_due.py [--dry-run]     # needs GH_TOKEN with actions:write on this repo and `gh`
Public log: workflow names, fire times and results only.
"""
import glob
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

from zoneinfo import ZoneInfo

import yaml
from croniter import croniter

REPO = os.environ.get("GITHUB_REPOSITORY", "SonnyForecast/collector-public")
WF_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".github", "workflows")
MAX_AGE_H = 20
STAGGER_S = 90   # seconds between two dispatches (40 until 20 Dec 2026: ~10 jobs in 6 min still hit the HF 1,000 calls / 5 min quota)
# started elsewhere: an external scheduler dispatches them at fixed times, or this workflow itself
SKIP = {"dispatch_due.yml", "eex_day.yml", "live_probe.yml"}
# the external scheduler starts these itself at 05:15 Zurich (energy_charts parts=load, eex_settlements);
# never start them here between 05:10 and 06:35 Zurich, so nothing queues in front of those runs
QUIET = {"energy_charts.yml": ("05:10", "06:35"), "eex_settlements.yml": ("05:10", "06:35")}
ZH = ZoneInfo("Europe/Zurich")
# inputs for a dispatch that stands in for a given cron (default: the workflow's own defaults)
INPUTS = {
    ("rte.yml", "17 5-20 * * *"): {"mode": "snapshot"},   # the dispatch default is history
    ("rte.yml", "41 4 * * 6"): {"mode": "history"},
    ("entsoe_market.yml", "30 12 * * *"): {"parts": "sdac"},   # afternoon fire = SDAC prices only
    ("iberia.yml", "41 12 * * *"): {"parts": "seen omie"},
    ("iberia.yml", "41 21 * * *"): {"parts": "seen omie market"},   # else a start after midnight skips the market part
}


def gh(*args):
    return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60)


def crons(path):
    y = yaml.safe_load(open(path, encoding="utf-8"))
    on = y.get(True, y.get("on")) or {}
    if not isinstance(on, dict) or "workflow_dispatch" not in on:
        return []
    return [c["cron"] for c in (on.get("schedule") or [])]


def runs_since(wf, t):
    """Runs of `wf` created at or after t, and whether one is queued / running."""
    r = gh("api", f"repos/{REPO}/actions/workflows/{wf}/runs?per_page=20&created=>={t:%Y-%m-%dT%H:%M:%SZ}",
           "--jq", "[.workflow_runs[] | .status]")
    if r.returncode != 0:
        return None, None
    st = json.loads(r.stdout or "[]")
    return len(st), any(s in ("queued", "in_progress", "waiting", "pending", "requested") for s in st)


def main():
    dry = "--dry-run" in sys.argv
    now = datetime.now(timezone.utc)
    done = 0
    for path in sorted(glob.glob(os.path.join(WF_DIR, "*.yml"))):
        wf = os.path.basename(path)
        cs = crons(path)
        if wf in SKIP or not cs:
            continue
        if wf in QUIET:
            a, b = QUIET[wf]
            if a <= now.astimezone(ZH).strftime("%H:%M") < b:
                print(f"{wf}: quiet window {a}-{b} Zurich (Modal prep_cron starts it)"); continue
        fire, cron = max((croniter(c, now).get_prev(datetime), c) for c in cs)
        if now - fire > timedelta(hours=MAX_AGE_H):
            continue
        n, busy = runs_since(wf, fire)
        if n is None:
            print(f"{wf}: could not list runs"); continue
        if n:
            print(f"{wf}: ok (fire {fire:%m-%d %H:%M} UTC, {n} run(s) since{', one running' if busy else ''})")
            continue
        inputs = INPUTS.get((wf, cron), {})
        if dry:
            print(f"{wf}: due since {fire:%m-%d %H:%M} UTC -> would dispatch {inputs or ''}"); continue
        if done:  # stagger: a burst of clones hits the HF dataset's 1,000 calls / 5 min quota (429, 9 Dec 2026)
            time.sleep(STAGGER_S)
        args = ["workflow", "run", wf, "-R", REPO]
        for k, v in inputs.items():
            args += ["-f", f"{k}={v}"]
        r = gh(*args)
        ok = r.returncode == 0
        done += ok
        print(f"{wf}: due since {fire:%m-%d %H:%M} UTC -> {'dispatched' if ok else 'dispatch failed'} {inputs or ''}")
    print(f"{done} workflow(s) dispatched")


if __name__ == "__main__":
    main()
