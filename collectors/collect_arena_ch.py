"""Energy Arena CH point board (challenge 40): public forecast curves of chosen participants per information cut-off.

Added 6 Dec 2026 (spot-ensemble live scoring, thread "Switch CH runs to 09:00, 10:00 and 10:55"): Telescope Energy's
own API gives 15-min values only for its 10:55 forecast; on Energy Arena its CH profile is "open after evaluation", so
the curves it submitted before each cut-off are public there. Cut-offs = minutes before the 11:00 CET deadline on D−1:
0 = 11:00, 60 = 10:00, 120 = 09:00, 240 = 07:00.

Source: GET https://api.energy-arena.org/api/v1/leaderboard/timeseries (no key) with participant_ids and
information_cutoff_offset_minutes_before_deadline; points = {ts (UTC), value (EUR/MWh)}, 15-min from ~Nov 2026 (hourly
before). Public forecasts there are CC BY 4.0 (attribution: Energy Arena + the participant).
Output: $DATA_ROOT/data/competitor/arena_ch_point.csv
        (participant, participant_id, cutoff_min, target_day, valid_utc, value, fetched_utc); rows are kept, a newer
        fetch replaces the same (participant, cutoff, valid_utc). Logs: counts and days only."""
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

API = "https://api.energy-arena.org/api/v1/leaderboard/timeseries"
PARTICIPANTS = {12: "TelescopeEnergy"}
CUTOFFS = [0, 60, 120, 240]


def main() -> int:
    out = Path(os.environ.get("DATA_ROOT", ".")) / "data" / "competitor" / "arena_ch_point.csv"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows, bad = [], 0
    for pid, name in PARTICIPANTS.items():
        for c in CUTOFFS:
            try:
                r = requests.get(API, params={"challenge_id": "40", "area": "CH", "participant_ids": str(pid),
                                              "information_cutoff_offset_minutes_before_deadline": str(c)}, timeout=120)
                r.raise_for_status()
                j = r.json()
            except Exception as ex:
                print(f"{name} cutoff {c}: failed {type(ex).__name__}"); bad += 1; continue
            if j.get("challenge_unit") != "EUR/MWh":
                print(f"{name} cutoff {c}: unexpected unit, skipped"); bad += 1; continue
            n = 0
            for p in j.get("participants") or []:
                if int(p.get("participant_id", -1)) != pid:
                    continue
                for pt in p.get("points") or []:
                    if pt.get("value") is None:
                        continue
                    rows.append({"participant": name, "participant_id": pid, "cutoff_min": c,
                                 "valid_utc": pd.Timestamp(pt["ts"]).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ"),
                                 "value": float(pt["value"]), "fetched_utc": now})
                    n += 1
            print(f"{name} cutoff {c}: {n} points")
    if not rows:
        print("no points"); return 1
    new = pd.DataFrame(rows)
    new["target_day"] = pd.to_datetime(new.valid_utc, utc=True).dt.tz_convert("Europe/Berlin").dt.strftime("%Y-%m-%d")
    cols = ["participant", "participant_id", "cutoff_min", "target_day", "valid_utc", "value", "fetched_utc"]
    new = new[cols]
    if out.exists():
        old = pd.read_csv(out)
        new = pd.concat([old, new])
    new = new.drop_duplicates(["participant", "cutoff_min", "valid_utc"], keep="last").sort_values(
        ["participant", "cutoff_min", "valid_utc"])
    out.parent.mkdir(parents=True, exist_ok=True)
    new.to_csv(out, index=False)
    g = new.groupby(["participant", "cutoff_min"]).target_day
    for (p, c), s in g:
        print(f"stored {p} cutoff {c}: {s.nunique()} days, {s.min()} .. {s.max()}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
