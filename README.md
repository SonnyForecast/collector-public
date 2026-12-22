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
| `backfill_history.yml` | One-off history to 2015 (parts): ENTSO-E load, flows, NTC, outages, EXAA, SDAC, Energy-Charts generation, EUA auctions; `prices` day-ahead CH/DE-LU/FR/IT-North/AT 2015–2018 into the Energy-Charts year files (joint DE-AT-LU price before Oct 2018); `load_de` German load before the zone split (DE + LU); `outages_de_it` DE_LU / IT_NORTH outages one year at a time (sequential; prefer `outages_history.yml`, one parallel job per zone and year) | manual |
| `gefs_reforecast.yml`, `gefs_operational.yml` | NOAA GEFS (AWS open data): v12 reforecast 2015–2019; operational 2020–2021 (v11 to 22 Sep 2020 at 1°, 6-hourly; v12 after at 0.5°), control run, leads 45–96 h | manual |
| `telescope.yml` | Telescope Energy public CH day-ahead forecast (`collect_telescope.py`, public API without key): 15-min P10/P50/P90 at the 10:55 gate (served after delivery, 14-day history) and QH MAE per decision time 09:00 / 10:00 / 10:55, into HPFC-data `data/competitor/`; benchmark for the CH live runs (added 5 Dec 2026) | daily 05:17 Zurich |
| `rivers_europe.yml` | River discharge (GloFAS via Open-Meteo Flood API) and Rhine water levels (Pegelonline, WSV); ENTSO-E generation per type, load, day-ahead prices, installed capacity for 16 European zones | rivers daily 06:53, Europe Saturdays (red run if a series has no row for 72 h) |
| `swissgrid_tenders.yml` | Swissgrid ancillary-service auction results (FCR / aFRR / mFRR capacity, per auction and 4-h block: prices, offered and awarded MW), 2015 → | 05:41, 12:41 |
| `balancing.yml` | ENTSO-E CH balancing (aFRR / mFRR activation prices, contracted capacity and prices, imbalance) and Swissgrid control-energy / control-area-balance files | daily 07:11 |
| `series_age.yml` | Daily freshness check of every scheduled HPFC-data series (age of the last value, recent holes; known source gaps listed in `checks/check_series_age.py`); red run on a problem | daily 09:47 |
| `data_quality.yml` | Data-quality check with safe fixes (`checks/dq_check.py`, rules in `checks/dq_rules.py`): value checks (price limits, outliers, unit shifts, frozen feeds, duplicates, off-grid timestamps) on top of the freshness check; re-runs the collector of a stale series or short hole (max 2 tries), never edits stored history; report, per-series status, fix log to HPFC-data `quality/`; red run when something is flagged for review | daily 10:17 |
| `hf_migrate.yml` | Runs the Hugging Face data migration (HPFC-data `tools/hf_migrate.py`: dry run, cut-over, rollback …) on free public minutes when HPFC-data `migration/request.txt` changes; result in HPFC-data `migration/done.txt` | every 10 min (exits at once without a new request) |
| `hf_forward.yml` | After the data cut-over to private Hugging Face storage (31 Dec 2026): forwards data commits that still reach HPFC-data on GitHub; exits at once before | hourly :50 |
| `britned.yml` | BritNed (GB–NL) day-ahead explicit capacity auctions from BritNed's Empire platform (`collect_britned.py`, public API without key): hourly marginal price, offered / requested / allocated MW, ATC, bidder counts and auction times per direction from 21 Sep 2023 (BritNed left JAO on 18 Sep 2023), into HPFC-data `data/britned/` in the `data/jao/borders_gb/` format; research use only ("All rights reserved") | daily 07:55, 08:55 (= 09:55 Zurich), 10:45 catch-up |
| `plant_limits.yml` | Inputs for nuclear river-cooling and Rhine low-water limits (`collect_plant_limits.py`, `collect_hydro_ch.py` part `foen_wt`; added 21 Dec 2026): Pegelonline / BfG water-level forecasts at Kaub, Koblenz, Köln, Duisburg, Emmerich (archived with issue and first-seen time) and Rhine gauge W / Q history from 2015 (DL-DE Zero 2.0); FOEN water temperature at all Swiss stations (open use, source FOEN); Hub'Eau river temperature near EDF plants (Licence Ouverte 2.0, published weeks to months late) and real-time river flow at each plant (hourly); SPW Wallonia Meuse temperature at Namur / Liège (licence not stated: research use until checked); EDF SA unavailabilities (all versions, from 2015) and REMIT messages incl. heat warnings, with publication and first-seen times (opendata.edf.fr, Licence Ouverte 2.0) | hourly 04–20 :23 (forecasts, EDF), 06:23 (rivers) |
| `rivers_europe.yml` part `energinet` | DK1 / DK2 generation by type from Energinet Energi Data Service (`collect_energinet.py`, CC BY 4.0), fallback for ENTSO-E DK_1 generation (stopped 4 Nov 2026) | daily 06:53 |
| `exaa_site.yml` | EXAA 10:15 auction results of FR, BE and NL (`collect_exaa_site.py`, public results page of exaa.at without key, latest 4 delivery days only): prices and volumes for hours, quarters and blocks with first-seen time, into HPFC-data `data/exaa/`; research use only (added 21 Dec 2026) | daily 09:40, 12:20 and 17:20 UTC |

Collected files are written to a private data repository (`DATA_ROOT`), not to this one, and the logs show only
counts and dates. Workflows that call `collectors/vintage.py` also keep every new or changed value with its capture time
(`data/vintage/raw/<tag>/`): an upper bound of when the source published it, for backtests without look-ahead. Each source keeps its own terms: Open-Meteo free tier and Energy-Charts data for non-commercial use,
ENTSO-E Transparency Platform terms of use, World Bank (CC BY 4.0), ICON data from DWD (CC BY 4.0), RTE eCO2mix / services-portal data (RTE terms; Jour Tempo asks for the credit "RTE, via Jour Tempo" when shown publicly).

Run locally: `DATA_ROOT=/path/to/data-repo python collectors/collect_weather_fc.py --status`
(ENTSO-E collectors need `ENTSOE_TOKEN`).
