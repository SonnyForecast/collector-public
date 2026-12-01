"""Supply-margin collectors (task 77), dry run 3: A71 unit lists with the fixed parser. Nothing is written.
Prints counts only (public logs). Earlier runs on this branch: update-time filter for outages works (DE_LU / IT_NORTH /
AT ~200 documents a day); A71 answers, but the unit sits in registeredResource.* (parser fixed)."""
import os, sys
from datetime import datetime, timezone
sys.path.insert(0, "collectors")
import collect_europe_fundamentals as cef

tok = os.environ.get("ENTSOE_TOKEN")
if not tok:
    print("SKIPPED: no ENTSOE_TOKEN"); sys.exit(0)
this = datetime.now(timezone.utc).year
for zone in cef.ZONES:
    df, ok = cef.units(tok, zone, cef.ZONES[zone], [2021, this, this + 1])
    if not len(df):
        print(f"{zone}: no units (years answered {ok})"); continue
    for y, g in df.groupby("year"):
        print(f"{zone} {y}: {len(g)} units, unique eic {g.unit_eic.nunique()}, named {g.unit_name.notna().sum()}, "
              f"voltage {g.voltage_kv.notna().sum()}, types {g.type.value_counts().to_dict()}")
