# collector-public

Small downloaders for **public energy-market and weather data**, run on a schedule by GitHub Actions.
This repository holds **code only**: no data is stored here, and the forecasting models live elsewhere.

| Workflow | Source | Schedule (UTC) |
|---|---|---|
| `weather_ecmwf.yml` | Open-Meteo: ECMWF IFS forecasts and by-lead history | daily 20:47 |
| `weather_icon.yml` | Open-Meteo: DWD ICON by-lead history | 02:13, 14:13 |
| `energy_charts.yml` | Energy-Charts (futures, generation, capacity), World Bank gas, EEX EUA auction results, ECB EUR/USD, ENTSO-E load | Saturday 05:27 |
| `entsoe_market.yml` | ENTSO-E Transparency Platform: outages with revisions, cross-border physical flows | daily 05:41 |
| `weather_gfs.yml` | NOAA GFS archived forecasts (dynamical.org, CC BY 4.0), 00 UTC runs from May 2021 | daily 03:37 |
| `rte.yml` | RTE (France): capacity-mechanism peak days (via Jour Tempo's compilation), Tempo colours (RTE services portal), eCO2mix consumption + RTE D−1 forecast; first-seen log of the day-ahead signals; RTE data-portal API with secret `RTE_CLIENT_B64` | hourly 05–20 (snapshot), Saturday 04:41 (history) |
| `rivers_europe.yml` | River discharge (GloFAS via Open-Meteo Flood API) and Rhine water levels (Pegelonline, WSV); ENTSO-E generation per type, load, day-ahead prices, installed capacity for 16 European zones | rivers daily 06:53, Europe Saturdays |

Collected files are written to a private data repository (`DATA_ROOT`), not to this one, and the logs show only
counts and dates. Each source keeps its own terms: Open-Meteo free tier and Energy-Charts data for non-commercial use,
ENTSO-E Transparency Platform terms of use, World Bank (CC BY 4.0), ICON data from DWD (CC BY 4.0), RTE eCO2mix / services-portal data (RTE terms; Jour Tempo asks for the credit "RTE, via Jour Tempo" when shown publicly).

Run locally: `DATA_ROOT=/path/to/data-repo python collectors/collect_weather_fc.py --status`
(ENTSO-E collectors need `ENTSOE_TOKEN`).
