"""Supply-margin collectors (task 77), dry run: nothing is written. Prints counts only (public logs).
1. A71 installed capacity per production unit: does every zone answer, how many units per type, current and next year.
2. Outage documents filtered by update time (PeriodStartUpdate / PeriodEndUpdate): does the filter work (fewer
   documents than without it) and how many documents a daily run of DE_LU / IT_NORTH / AT would fetch."""
import os, sys, time
from datetime import datetime, timedelta, timezone
sys.path.insert(0, "collectors")
import entsoe_api
import collect_europe_fundamentals as cef
import collect_entsoe_market as cem

tok = os.environ.get("ENTSOE_TOKEN")
if not tok:
    print("SKIPPED: no ENTSOE_TOKEN"); sys.exit(0)
now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
this = now.year

print("== 1. A71 units")
for zone in ["CH", "DE_LU", "FR", "IT_NORTH", "AT", "NL", "BE", "PL", "CZ", "ES"]:
    df, ok = cef.units(tok, zone, cef.ZONES[zone], [this - 1, this, this + 1])
    if not len(df):
        print(f"{zone}: no units (years answered {ok})"); continue
    for y, g in df.groupby("year"):
        types = g.type.value_counts().to_dict()
        print(f"{zone} {y}: {len(g)} units, {g.unit_eic.nunique()} eic, voltage given {g.voltage_kv.notna().sum()}, "
              f"types {types}")

print("== 2. outages, update-time filter")
def count(zone, doc, t0, t1, upd):
    tw = time.time()
    try:
        r = cem.outage_window(tok, zone, doc, t0, t1, upd=upd, max_depth=0)
    except Exception as e:
        return f"FAILED {str(e)[:120]}"
    docs = len({(x["mrid"], x["revision"]) for x in r})
    return f"{docs} documents, {len(r)} rows, {time.time() - tw:.0f} s"

for zone in ["AT", "IT_NORTH", "DE_LU"]:
    for doc in ["A80", "A77"]:
        w0, w1 = now, now + timedelta(days=14)
        print(f"{zone} {doc} events next 14 d, no filter: {count(zone, doc, w0, w1, None)}")
        print(f"{zone} {doc} events next 14 d, updated last 3 d: "
              f"{count(zone, doc, w0, w1, (now - timedelta(days=3), now + timedelta(hours=1)))}")
        print(f"{zone} {doc} events -365 d..+730 d, updated last 3 d (daily run size): "
              f"", end="")
        tot = []
        for k in range(3):
            a = now - timedelta(days=365) + timedelta(days=365 * k)
            tot.append(count(zone, doc, a, a + timedelta(days=365), (now - timedelta(days=3), now + timedelta(hours=1))))
        print(" | ".join(tot))
