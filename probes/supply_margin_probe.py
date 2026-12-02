"""Supply-margin collectors (task 77), dry run 4 (2 Dec 2026): are the per-year outage files complete? Nothing is
written; prints counts only (public logs).
The first outages_live_IT_NORTH file holds ~60 new A80 messages a day, the per-year file outages_IT_NORTH_2026 only
~15 a day for November and almost none for May-June 2026. The year file came from one year-long query that ended on a
short page near the 4800-offset limit without splitting. Compare document / outage counts of short windows with the
same days inside the year-long answer.
Earlier runs: update-time filter works; A71 unit lists answer (parser fixed in run 3)."""
import os, sys, time
from datetime import datetime, timezone
sys.path.insert(0, "collectors")
import entsoe_api
import collect_entsoe_market as cem

tok = os.environ.get("ENTSOE_TOKEN")
if not tok:
    print("SKIPPED: no ENTSOE_TOKEN"); sys.exit(0)
U = timezone.utc
D = lambda *a: datetime(*a, tzinfo=U)


def pages(zone, doc, t0, t1):
    """Raw paging without splitting: documents per page and the total."""
    n, off, sizes = 0, 0, []
    while off <= 4800:
        docs = entsoe_api.fetch(tok, {"documentType": doc, "BiddingZone_Domain": cem.EIC[zone],
                                      "periodStart": cem.ymdhm(t0), "periodEnd": cem.ymdhm(t1), "offset": off})
        k = 0 if not docs else (len(docs) if isinstance(docs, list) else 1)
        sizes.append(k); n += k
        if k < cem.PAGE:
            break
        off += cem.PAGE; time.sleep(0.5)
    return n, sizes


def mrids(zone, doc, t0, t1):
    rows = cem.outage_window(tok, zone, doc, t0, t1, max_depth=8)
    return {r["mrid"] for r in rows}, len(rows)


for zone in ("IT_NORTH", "DE_LU"):
    n, sizes = pages(zone, "A80", D(2026, 1, 1), D(2026, 12, 1))
    print(f"{zone} A80 year 2026-01-01..12-01 raw: {n} documents, {len(sizes)} pages, last page {sizes[-1]}"
          f"{' (offset limit reached)' if len(sizes) > 24 else ''}")
    for a, b in [((2026, 11, 25), (2026, 11, 30)), ((2026, 5, 1), (2026, 7, 1))]:
        t0, t1 = D(*a), D(*b)
        n, sizes = pages(zone, "A80", t0, t1)
        m, r = mrids(zone, "A80", t0, t1)
        print(f"{zone} A80 {t0:%m-%d}..{t1:%m-%d}: raw {n} documents ({len(sizes)} pages); split fetch {r} rows, "
              f"{len(m)} outages")
