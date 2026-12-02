"""Supply-margin / outage re-test (task 6b), dry run 8 (2 Dec 2026): is the CH / FR outage archive
(outages_<zone>.csv.gz, fetched daily in long windows) complete? Nothing is written; prints counts only (public logs).
For one-month windows, the number of outages (mRID) whose period overlaps the window, fetched with --split-pages
(complete answers, probes 5-7). Compared offline with the stored archive."""
import os, sys, time
from datetime import datetime, timezone
sys.path.insert(0, "collectors")
import collect_entsoe_market as cem

tok = os.environ.get("ENTSOE_TOKEN")
if not tok:
    print("SKIPPED: no ENTSOE_TOKEN"); sys.exit(0)
U = timezone.utc
cem.SPLIT_PAGES = True
WIN = [((2023, 2, 1), (2023, 3, 1)), ((2024, 11, 1), (2024, 12, 1)), ((2025, 6, 1), (2025, 7, 1)),
       ((2026, 10, 1), (2026, 11, 1))]
for zone in ("CH", "FR"):
    for a, b in WIN:
        t0, t1 = datetime(*a, tzinfo=U), datetime(*b, tzinfo=U)
        for doc in cem.OUTAGE_DOCS:
            t = time.time()
            rows = cem.outage_window(tok, zone, doc, t0, t1)
            print(f"{zone} {doc} {t0:%Y-%m}: {len(rows)} rows, {len({r['mrid'] for r in rows})} outages, "
                  f"{time.time() - t:.0f} s", flush=True)
