"""Best-inputs thread (7 Dec 2026): licence text of Energy-Charts price / power responses, and field names, licences
and update times of early national forecasts (Elia BE, Energinet DK). Prints licence strings, field names, counts and
timestamps only (public logs), never values."""
import requests
from datetime import datetime, timezone
S = requests.Session(); S.headers["User-Agent"] = "collector-public probe"
print("now UTC", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"))
import time
for bzn in ["FR", "AT", "IT-North", "FR", "IT-North", "AT"]:
    for s, e in [("2026-11-10", "2026-11-11"), ("2019-03-01", "2019-03-02")]:
        time.sleep(8)
        try:
            r = S.get("https://api.energy-charts.info/price", params={"bzn": bzn, "start": s, "end": e}, timeout=60)
            j = r.json()
            print(f"EC price {bzn} {s}: HTTP {r.status_code} license_info={j.get('license_info')!r} n={len(j.get('price') or [])}")
        except Exception as ex:
            print(f"EC price {bzn} {s}: ERR {type(ex).__name__}")
