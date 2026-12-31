"""Rules for the automated data-quality job (checks/dq_check.py, workflow data_quality.yml).

Units and resolution (4 Dec 2026): collectors check the units ENTSO-E declares (MW power, EUR/MWh) before
storing (entsoe_api.check_units); the daily check flags a change of time step (15 / 30 / 60 min) and isolated
x2 / x4 jumps (sub-hourly values summed instead of averaged, energy stored as power).

Time zones (4 Dec 2026): every series is stored in UTC; the daily check flags non-UTC offsets, wrong row counts
on DST days, hour shifts (solar timing, lag against a second copy) and price holes off the CET delivery day
(checks/dq_time.py).

Fix rule (2 Dec 2026): safe fixes only, flag the rest.
- Auto-fix only safe, reversible cases: re-fetch missing or late data from the original source (which also takes up
  official source revisions) and re-run a collector after a timeout or failed window.
- Never interpolate, clip or overwrite values in stored history.
- Flag outliers, unit or time shifts, duplicates and long gaps for review.
- Log every fix with a before / after record (HPFC-data quality/dq_fixlog.csv).
- A series that is stale or fails a check is marked "blocked" in quality/dq_status.json.

This repository is public: no data values here, only names, limits and options.
"""
import re

# How many automatic re-fetches one problem gets before it is flagged, and how many workflow dispatches
# one run may start (Actions minutes).
MAX_ATTEMPTS = 2
MAX_DISPATCH_PER_RUN = 6
# A hole longer than this (hours) is never retried blindly: it is flagged at once (a long hole is a source or
# collector problem, not a late fetch).
LONG_GAP_H = 72

# Value checks (hourly CSV series only; the last VALUE_RECENT_D days are judged against the VALUE_BASE_D days before).
VALUE_RECENT_D = 7
VALUE_BASE_D = 53
PRICE_MIN, PRICE_MAX = -500.0, 4000.0      # SDAC harmonised min / max clearing price (EUR/MWh)
OUT_K = 1.0       # volume outlier: beyond the base max (min) by more than OUT_K x the base range (not prices)
UNIT_RATIO = 200.0                         # mean of the recent days vs the base days (kW <-> MW is x1000)
# "Small relative to the zone" (2 Dec 2026): a column is checked for unit shifts and outliers only where its size
# matters for the zone. Zone size = sum of the mean absolute values of all volume columns of the file over the base
# days (generation file: total generation of the zone; load file: the zone's load; flows file: all Swiss borders).
ZONE_SHARE = 0.005                         # ignore values / columns below 0.5 % of the zone size
FLAT_RUN = 48                              # identical non-zero values in a row (stuck feed)
NEG_OK = re.compile(r"cons|pump|storage|battery|flow|net|import|export|cross|trad|>|balance|load|^ex_", re.I)   # columns that may be negative (ex_<line>: Energinet interconnector flows, + = into the area, 6 Dec 2026)
SPIKE_LO, SPIKE_HI = 1.8, 5.0             # isolated jump vs the median of the 6 hours before (x2 = 30-min, x4 = 15-min)
SPIKE_COLS = re.compile(r"actual_mw|forecast_mw|^load|consumption|nuclear", re.I)   # smooth series only (pumped
                                           # storage, solar, wind ramps are real)
LOAD_RATIO = (0.8, 1.25)                   # actual / day-ahead forecast load per hour
LOAD_RATIO_HOURS = 12                      # flag when this many hours of the last 7 days fall outside
PRICE_COL = re.compile(r"price|eur_mwh", re.I)

# Series -> collector-public workflow and inputs that re-fetch it. `{zone}` / `{year}` are filled from the file
# name. Series not listed here (e.g. those written by HPFC-data's own workflows) cannot be fixed automatically and
# are flagged at once.
FIXES = [
    (re.compile(r"^entsoe/europe/(gen|load|price)_(?P<zone>[A-Z]{2}(?:_[A-Z0-9]+)?)_(?P<year>\d{4})\.csv$"),
     "rivers_europe.yml", {"parts": "europe", "zones": "{zone}", "years": "{year}", "europe_parts": "{part}",
                           "force": "1"}),
    (re.compile(r"^entsoe/load_(?!weekahead)"), "energy_charts.yml", {}),
    (re.compile(r"^energinet/prodex_"), "rivers_europe.yml", {"parts": "energinet"}),
    (re.compile(r"^rivers/"), "rivers_europe.yml", {"parts": "rivers"}),
    (re.compile(r"^entsoe/sdac_"), "entsoe_market.yml", {"parts": "sdac"}),
    (re.compile(r"^entsoe/exaa_"), "entsoe_market.yml", {"parts": "exaa"}),
    (re.compile(r"^entsoe/flows_ch_"), "entsoe_market.yml", {"parts": "flows"}),
    (re.compile(r"^entsoe/ntc_ch_"), "entsoe_market.yml", {"parts": "ntc"}),
    (re.compile(r"^entsoe/outages_live_"), "entsoe_market.yml", {"parts": "outages_live"}),
    (re.compile(r"^entsoe/outages_"), "entsoe_market.yml", {"parts": "outages"}),
    (re.compile(r"^entsoe/reservoirs_"), "entsoe_market.yml", {"parts": "reservoirs"}),
    (re.compile(r"^weather_fc/history_ens_ring/"), "weather_ecmwf_ens.yml", {"sets": "ring"}),
    (re.compile(r"^weather_fc/history_ens/"), "weather_ecmwf_ens.yml", {"sets": "core"}),
    (re.compile(r"^weather_fc/history_gfs/"), "weather_gfs.yml", {}),
    (re.compile(r"^weather_fc/history_icon/"), "weather_icon.yml", {}),
    (re.compile(r"^weather_fc/(history|live)/"), "weather_ecmwf.yml", {}),
    (re.compile(r"^rte/"), "rte.yml", {"mode": "history"}),   # snapshot mode rewrites only signal_log.csv
    (re.compile(r"^mastr/"), "mastr_solar.yml", {}),
]
EUROPE_PART = {"gen": "gen", "load": "load", "price": "price"}

# Flags reviewed and accepted (problem id prefix, reason, date). They are reported as notes, not again as problems.
ACCEPTED = [
    ("outlier:entsoe/europe/gen_SE_1.csv", "SE_1 'other' ~94 MW since 1 Dec, same at the source (ENTSO-E copy)",
     "2026-12-04, user"),
    ("timezone:entsoe/europe/gen_BG.csv", "BG 'solar' output after sunset since late 2025 (likely battery output "
     "reported as solar), same in the independent ENTSO-E copy; not a time-zone shift", "2026-12-05, user"),
    ("timezone:energinet/prodex_DK", "UTC 00:00 of the October clock-change day missing every year (2025, 2026), "
     "1 hour per year; gap left empty", "2026-12-05, user"),
    ("resolution:energy_charts/spot_years/CH", "Energy-Charts lacks CH 30 Nov 2026 22:15-22:45 UTC (ENTSO-E has them); "
     "3 quarter-hours left empty", "2026-12-05, user"),
    ("outlier:entsoe/europe/gen_NO_4.csv", "NO_4 gas ~138 -> ~70 MW 3 Dec 12:00 - 4 Dec 02:00 UTC 2026, a plant dip "
     "(similar dips Mar / Jun 2026), values kept", "2026-12-08, user"),
    # CH actual load from ENTSO-E (4 Dec 2026): readers use Swissgrid where it exists,
    # else ENTSO-E with hours outside 0.8-1.25 x the TSO forecast replaced by that forecast;
    # live inputs blank values outside 0.4-2.5 x the 28-day median. Stored values kept.
    ("load_ratio:entsoe/load_CH", "CH actual load outside 0.8-1.25 x forecast: handled by readers (Swissgrid / "
     "forecast replacement)", "2026-12-04, user"),
    ("outlier:entsoe/load_CH.csv", "CH actual load spike (e.g. 3 Dec 2026 23:00 UTC), same at the ENTSO-E source; "
     "handled by readers and the live gate", "2026-12-04, user"),
    ("outlier:entsoe/europe/load_CH.csv", "same as outlier:entsoe/load_CH.csv", "2026-12-04, user"),
    ("outlier:entsoe/europe/gen_BE.csv", "BE oil 216 / 229 MW on 7 Dec 2026 16-17 UTC (prior max 107), peakers on a "
     "cold evening; values kept", "2026-12-11, user"),
    ("flat:entsoe/europe/gen_NO_2.csv", "NO_2 gas at 14.0 MW for 53 h to 14 Dec 2026 (its usual floor since late Nov, "
     "max 18.5 MW); small plant, values kept", "2026-12-15, user"),
    ("timezone:entsoe/load_CH.csv", "CH actual load noisy and ~1 h late vs Swissgrid from 2 Nov 2026 (same in the "
     "europe/ copy, not DST); readers use the TSO forecast there until Swissgrid covers it", "2026-12-15, user"),
    ("outlier:entsoe/europe/gen_SK.csv", "SK oil ~117 MW on 15 Dec 2026 09-11 UTC (usual ~59, a second unit), same "
     "in the independent ENTSO-E copy; values kept", "2026-12-19, user"),
    ("timezone:entsoe/europe/gen_EE.csv", "EE 'solar' holds 60-80 MW after sunset (Dec 2026), same at the source; not a "
     "time shift. Readers count solar outside daylight as an unknown-type plant; under watch", "2026-12-19, user"),
    ("outlier:entsoe/europe/gen_NO_2.csv", "NO_2 pumped-storage consumption ~317 then ~502 MW overnight 17-19 Dec 2026 "
     "(usually idle), same at the source; cheap-night pumping, values kept", "2026-12-20, user"),
    ("outlier:entsoe/europe/gen_NL.csv", "NL nuclear (Borssele) 0 MW 18 Dec 2026 14 UTC - 19 Dec 11 UTC, "
     "same in the independent ENTSO-E copy; same window as the NL load / 19 Dec price holes, so likely a "
     "publication outage rather than a trip. Values kept; spot-ensemble readers treat the window as a gap (PR 311)",
     "2026-12-20, user (merge of the PR that adds this line)"),
    ("outlier:entsoe/europe/gen_SI.csv", "SI nuclear one 0 MW quarter-hour 22 Dec 2026 12:45 UTC between ~700 MW, same at "
     "the source; readers treat a lone nuclear zero as missing (rule for 7 Jan 2027), stored value kept", "2026-12-23, user"),
    ("flat:entsoe/europe/gen_IT_NORTH.csv", "IT_NORTH oil: small whole-MW series that often repeats one value for days, "
     "same in the independent ENTSO-E copy (Dec 2026); values kept", "2026-12-25, daily review"),
    ("unit_shift:entsoe/europe/gen_DE_AMPRION.csv", "one-off control-area file, not refreshed after 21 Dec 2026 10:00 UTC; "
     "its last 7 days hold only five night hours of pumping consumption (0-1 MW), earlier weeks normal; values kept",
     "2026-12-27, daily review"),
    ("unit_shift:entsoe/europe/gen_LV.csv", "LV gas ~0-0.6 MW from 24 Dec 2026 (300-480 MW the week before), same in the "
     "independent ENTSO-E copy; plants off over the holidays, not a unit change; values kept", "2026-12-31, daily review"),
]

# Options for each kind of problem: (option, consequence). The first option marked "*" is the
# recommendation unless the daily review finds better evidence (e.g. an independent copy has the data).
OPTIONS = {
    "stale": [
        ("* Mark as a source gap", "Checked against an independent copy first; if the source has nothing either, the "
                                   "series goes on the known-gap list and the alert stops until the source resumes."),
        ("Switch to a backup source", "Collect the same data from another publisher (as Energinet for DK_1)."),
        ("Fix the collector", "Look for a code or API change in the collector and repair it, then re-fetch."),
        ("Raise the age limit", "Accept that this series arrives later than its current limit."),
    ],
    "hole": [
        ("* Mark as a source gap", "If the independent copy has the same hole, list it as known; readers keep NaN."),
        ("Re-fetch a wider window", "Re-run the collector with force over the whole month or year once more."),
        ("Fix the collector", "If the source has the data, the collector drops it: find and repair the cause."),
    ],
    "long_gap": [
        ("* Investigate the collector", "A hole this long is rarely a late fetch: check the collector log and the "
                                       "source, then re-fetch the window."),
        ("Mark as a source gap", "If the source has nothing either, list it as known; readers keep NaN."),
        ("Switch to a backup source", "Fill the window from another publisher in its own file."),
    ],
    "bounds": [
        ("* Re-fetch to compare", "Re-fetch the window; if the source still shows the value, it is the published "
                                 "value and is accepted."),
        ("Exclude in readers", "Readers drop these rows (stored history unchanged)."),
        ("Accept as real", "Stop flagging these rows."),
    ],
    "outlier": [
        ("* Compare with an independent copy", "If another publisher shows the same value, accept it as real."),
        ("Exclude in readers", "Readers drop these rows (stored history unchanged)."),
        ("Accept as real", "Stop flagging these rows."),
    ],
    "unit_shift": [
        ("* Fix the collector", "Convert to the right unit at collection and re-fetch the affected window."),
        ("Rule in readers", "Readers rescale or drop the affected rows (stored history unchanged)."),
        ("Accept as real", "The level change is genuine (e.g. a new plant or a new definition)."),
    ],
    "flat": [
        ("* Re-fetch to compare", "A frozen feed is often fixed at the source later; re-fetch the window."),
        ("Exclude in readers", "Readers treat the frozen rows as missing."),
        ("Accept as real", "Stop flagging these rows."),
    ],
    "duplicate": [
        ("* Fix the collector", "Store one row per timestamp from now on; a one-off clean-up of the stored copies "
                                "by workflow, only with your OK."),
        ("Deduplicate on read", "Leave the files; every reader keeps the last row per timestamp."),
        ("Accept as real", "Stop flagging (e.g. the source publishes revisions as extra rows on purpose)."),
    ],
    "resolution": [
        ("* Fix the collector", "Make it average sub-hourly values into hourly power (MW), keep only complete hours, "
                                "and re-fetch the affected window."),
        ("Rule in readers", "Readers drop the affected rows (stored history unchanged)."),
        ("Accept as real", "The source really changed its resolution or the jump is genuine."),
    ],
    "load_ratio": [
        ("* Compare with the independent copy", "If the source has the same values, it is a source error: mark the "
                                               "window and let readers use the forecast or another source there."),
        ("Re-fetch the window", "If the independent copy differs, re-fetch from the source and compare again."),
        ("Accept as real", "The load really differed from the forecast (e.g. an outage or a holiday)."),
    ],
    "timezone": [
        ("* Fix the collector", "Convert to UTC at collection (or read the source's UTC field) and re-fetch the "
                                "affected window."),
        ("Rule in readers", "Readers shift or drop the affected rows (stored history unchanged)."),
        ("Accept as the source's timing", "The source itself publishes it this way (checked against an independent "
                                          "copy); listed as known, readers decide."),
    ],
    "timing": [
        ("* Collect it earlier", "Start that collector from the Modal schedule before the run's bundle (as for the "
                                 "EEX settlements and actual load since 4 Dec); Live thread."),
        ("Fetch it in the run", "The run fetches the input itself at run time, as it does for prices and weather."),
        ("Use an older value", "Change the input's rule to the last value that is reliably in time (e.g. D−3), in "
                               "the backtest too, so live and backtest match."),
    ],
    "misaligned": [
        ("* Fix the collector", "Timestamps off the 15-min grid point to a time-zone or parsing bug; repair and "
                                "re-fetch."),
        ("Rule in readers", "Readers round to the grid (stored history unchanged)."),
    ],
    "unreadable": [
        ("* Fix the collector", "The file cannot be parsed; repair the writer and re-fetch."),
        ("Restore the previous version", "Revert the file to its last readable commit by workflow, only with your OK."),
    ],
    "fix_failed": [
        ("* Mark as a source gap", "Two re-fetches did not fill it; if the independent copy also lacks it, list it "
                                   "as known."),
        ("Fix the collector", "The source has the data but the collector does not store it: repair the cause."),
        ("Try again later", "Some sources publish late; retry in a few days."),
    ],
}
