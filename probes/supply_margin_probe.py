"""Supply-margin collectors (task 77), dry run 7 (2 Dec 2026): how much does --split-pages recover? Nothing is
written; prints counts only (public logs). IT_NORTH and DE_LU A80 + A77, 1 Jan - 1 Dec 2026, windows split while an
answer is a full page (collect_entsoe_market.SPLIT_PAGES), vs the stored per-year files (IT_NORTH 2026: 3464 outages;
DE_LU 2026: see the file)."""
import os, sys, time
from datetime import datetime, timezone
sys.path.insert(0, "collectors")
import collect_entsoe_market as cem

tok = os.environ.get("ENTSOE_TOKEN")
if not tok:
    print("SKIPPED: no ENTSOE_TOKEN"); sys.exit(0)
U = timezone.utc
cem.SPLIT_PAGES = True
for zone in ("IT_NORTH", "DE_LU"):
    for doc in cem.OUTAGE_DOCS:
        t = time.time()
        rows = cem.outage_window(tok, zone, doc, datetime(2026, 1, 1, tzinfo=U), datetime(2026, 12, 1, tzinfo=U))
        ids = {r["mrid"] for r in rows}
        print(f"{zone} {doc} 2026-01-01..12-01 split: {len(rows)} rows, {len(ids)} outages, {time.time() - t:.0f} s",
              flush=True)
