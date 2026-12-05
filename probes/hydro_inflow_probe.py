#!/usr/bin/env python3
"""Probe round 3 (5 Dec 2026): which Open-Meteo archive snow variables are non-null for ERA5-Land / ERA5 in the Alps.
Logs: non-null counts only."""
import requests
U = "https://archive-api.open-meteo.com/v1/archive"
for model in ["era5_land", "era5", "best_match", "ecmwf_ifs"]:
    for kind, var in [("hourly", "snow_depth_water_equivalent"), ("hourly", "snow_depth"), ("hourly", "snowfall"),
                      ("hourly", "precipitation"), ("daily", "snowfall_sum"), ("daily", "precipitation_sum"),
                      ("daily", "snow_depth_water_equivalent_mean"), ("daily", "snow_depth_mean")]:
        r = requests.get(U, params={"latitude": 46.08, "longitude": 7.40, "start_date": "2015-01-01", "end_date": "2015-03-31",
                                    "models": model, kind: var, "timezone": "GMT"}, timeout=120)
        if r.ok:
            v = r.json().get(kind, {}).get(var, [])
            print(model, kind, var, "n", len(v), "non-null", sum(x is not None for x in v), "unit", r.json().get(kind + "_units", {}).get(var),
                  "elev", r.json().get("elevation"))
        else:
            print(model, kind, var, r.status_code, r.text[:120])
