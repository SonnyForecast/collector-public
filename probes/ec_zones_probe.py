"""Which SDAC bidding zones does Energy-Charts /price serve, from which year, with which licence (Multizone chat,
3 Dec 2026)? Prints counts, first year and licence text only."""
import time
import requests

ZONES = ["ES", "PT", "SI", "HR", "HU", "SK", "RO", "BG", "GR", "FI", "EE", "LV", "LT",
         "NO1", "NO2", "NO3", "NO4", "NO5", "SE1", "SE2", "SE3", "SE4",
         "IT-Centre-North", "IT-Centre-South", "IT-South", "IT-Sicily", "IT-Sardinia", "IT-Calabria",
         "IT-North", "ME", "RS", "MK", "AL", "BA", "XK", "GB", "IE", "NIE"]
S = requests.Session(); S.headers["User-Agent"] = "collector-public probe"
for z in ZONES:
    out = []
    for y in (2026, 2015):
        try:
            for k in range(6):
                r = S.get(f"https://api.energy-charts.info/price?bzn={z}&start={y}-11-01&end={y}-11-03", timeout=60)
                if r.status_code != 429:
                    break
                time.sleep(30 * (k + 1))   # rate limit: back off
            if r.status_code != 200:
                out.append(f"{y}:HTTP{r.status_code}"); continue
            j = r.json()
            px = j.get("price") or []
            out.append(f"{y}:{sum(p is not None for p in px)}/{len(px)}")
            lic = j.get("license_info", "")
        except Exception as e:
            out.append(f"{y}:{type(e).__name__}")
        time.sleep(8)
    print(f"{z}: {' '.join(out)} | licence: {str(locals().get('lic', ''))[:90]}", flush=True)
