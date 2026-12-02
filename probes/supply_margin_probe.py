"""Supply-margin collectors (task 77), dry run 5 (2 Dec 2026): which outage query window is complete? Nothing is
written; prints counts only (public logs).
Run 4: IT_NORTH A80, a year-long query returns 4583 documents and ends on a short page (no offset limit), but
25-30 Nov alone returns 185 and May-June 457 (the per-year file has 34 / 56 there). So long windows silently lose
documents. Here: are the outages (mRID) of short windows contained in the longer ones, and from which window length on
do they get lost? Windows 5 days, 14 days, 1 month, 3 months, 1 year, all ending 30 Nov 2026."""
import os, sys
from datetime import datetime, timezone
sys.path.insert(0, "collectors")
import collect_entsoe_market as cem

tok = os.environ.get("ENTSOE_TOKEN")
if not tok:
    print("SKIPPED: no ENTSOE_TOKEN"); sys.exit(0)
U = timezone.utc
END = datetime(2026, 11, 30, tzinfo=U)
WIN = [("5d", datetime(2026, 11, 25, tzinfo=U)), ("14d", datetime(2026, 11, 16, tzinfo=U)),
       ("1m", datetime(2026, 10, 31, tzinfo=U)), ("3m", datetime(2026, 8, 31, tzinfo=U)),
       ("1y", datetime(2026, 1, 1, tzinfo=U))]

for zone in ("IT_NORTH", "AT", "DE_LU"):
    sets = {}
    for name, t0 in WIN:
        rows = cem.outage_window(tok, zone, "A80", t0, END, max_depth=8)
        sets[name] = {r["mrid"] for r in rows}
        print(f"{zone} A80 {name} ({t0:%Y-%m-%d}..{END:%m-%d}): {len(rows)} rows, {len(sets[name])} outages", flush=True)
    names = [w[0] for w in WIN]
    for a, b in zip(names, names[1:]):
        miss = len(sets[a] - sets[b])
        print(f"{zone}: outages of {a} missing in {b}: {miss} of {len(sets[a])}", flush=True)
