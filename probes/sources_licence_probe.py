"""Best-inputs thread (7 Dec 2026): licence text of Energy-Charts price / power responses, and field names, licences
and update times of early national forecasts (Elia BE, Energinet DK). Prints licence strings, field names, counts and
timestamps only (public logs), never values."""
import requests
from datetime import datetime, timezone
S = requests.Session(); S.headers["User-Agent"] = "collector-public probe"
print("now UTC", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"))
for bzn in ["CH", "FR", "AT", "IT-North", "DE-LU", "NL"]:
    for s, e in [("2026-12-01", "2026-12-02"), ("2021-06-01", "2021-06-02")]:
        try:
            r = S.get("https://api.energy-charts.info/price", params={"bzn": bzn, "start": s, "end": e}, timeout=60)
            j = r.json()
            print(f"EC price {bzn} {s}: HTTP {r.status_code} license_info={j.get('license_info')!r} n={len(j.get('price') or [])}")
        except Exception as ex:
            print(f"EC price {bzn} {s}: ERR {type(ex).__name__}")
for c in ["ch", "fr", "at", "it"]:
    try:
        r = S.get("https://api.energy-charts.info/public_power", params={"country": c, "start": "2026-12-01", "end": "2026-12-01"}, timeout=60)
        j = r.json(); print(f"EC public_power {c}: HTTP {r.status_code} license_info={j.get('license_info')!r}")
    except Exception as ex:
        print(f"EC public_power {c}: ERR {type(ex).__name__}")
# Elia open data: dataset metadata (licence, fields, last modified)
for ds in ["ods031", "ods032", "ods086", "ods087", "ods001", "ods002", "ods003", "ods008", "ods177", "ods178"]:
    try:
        r = S.get(f"https://opendata.elia.be/api/explore/v2.1/catalog/datasets/{ds}", timeout=60)
        j = r.json(); m = j.get("metas", {}).get("default", {})
        print(f"Elia {ds}: HTTP {r.status_code} title={m.get('title')!r} license={m.get('license')!r} "
              f"modified={m.get('modified')} fields={[f['name'] for f in j.get('fields', [])]}")
    except Exception as ex:
        print(f"Elia {ds}: ERR {type(ex).__name__}")
# Energinet: forecast datasets
for ds in ["Forecasts_Hour", "Forecasts_5Min", "Forecasts_15Min"]:
    try:
        r = S.get(f"https://api.energidataservice.dk/dataset/{ds}", params={"limit": 3, "sort": "HourUTC DESC"}, timeout=60)
        j = r.json(); rec = j.get("records") or []
        print(f"Energinet {ds}: HTTP {r.status_code} total={j.get('total')} fields={list(rec[0]) if rec else []} "
              f"latest_time_fields={ {k: v for k, v in (rec[0] if rec else {}).items() if 'UTC' in k or 'Time' in k} }")
    except Exception as ex:
        print(f"Energinet {ds}: ERR {type(ex).__name__}")
