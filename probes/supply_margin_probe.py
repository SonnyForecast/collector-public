"""Supply-margin collectors (task 77), dry run 6 (2 Dec 2026): which outage query window is complete? Nothing is
written; prints counts only (public logs).
Run 5 (A80, windows ending 30 Nov 2026): longer windows lose outages (mRID) that shorter ones return — DE_LU 5 days
252 outages, 95 of them missing in the 14-day window; IT_NORTH / AT lose 15-33 % from 3 months on. Here:
  (a) union of 1-day windows 25-30 Nov vs one 5-day window vs two 3-day windows (DE_LU, IT_NORTH, FR, AT);
  (b) the daily live query (update filter last 3 days, event window 1 year back to 2 years ahead, as
      `outages --since-update 3`) vs the same update filter on 1-day event windows 25 Nov - 6 Dec."""
import os, sys
from datetime import datetime, timedelta, timezone
sys.path.insert(0, "collectors")
import collect_entsoe_market as cem

tok = os.environ.get("ENTSOE_TOKEN")
if not tok:
    print("SKIPPED: no ENTSOE_TOKEN"); sys.exit(0)
U = timezone.utc
D = lambda *a: datetime(*a, tzinfo=U)
now = datetime.now(U)
upd = (now - timedelta(days=3), now + timedelta(hours=1))


def ids(zone, t0, t1, **kw):
    return {r["mrid"] for r in cem.outage_window(tok, zone, "A80", t0, t1, max_depth=8, **kw)}


def union(zone, t0, t1, step, **kw):
    s, t = set(), t0
    while t < t1:
        s |= ids(zone, t, min(t1, t + step), **kw); t += step
    return s


for zone in ("DE_LU", "IT_NORTH", "FR", "AT"):
    a, b = D(2026, 11, 25), D(2026, 11, 30)
    u1 = union(zone, a, b, timedelta(days=1))
    u3 = union(zone, a, b, timedelta(days=3))
    s5 = ids(zone, a, b)
    print(f"{zone} (a) 25-30 Nov: 1-day union {len(u1)}, 3-day union {len(u3)}, 5-day {len(s5)}; "
          f"1d not in 3d {len(u1 - u3)}, 1d not in 5d {len(u1 - s5)}, 5d not in 1d {len(s5 - u1)}", flush=True)
    live = ids(zone, now - timedelta(days=365), now + timedelta(days=730), upd=upd)
    l1 = union(zone, D(2026, 11, 25), D(2026, 12, 6), timedelta(days=1), upd=upd)
    print(f"{zone} (b) updated last 3 days: live-style query {len(live)}, 1-day event windows 25 Nov-6 Dec {len(l1)}; "
          f"1d not in live {len(l1 - live)}, live not in 1d {len(live - l1)}", flush=True)
