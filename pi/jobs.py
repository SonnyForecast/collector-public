"""What the Raspberry Pi collects and when (Europe/Zurich clock). Read by pi_collect.py.

Each job runs an existing collector of this repo in its own local data folder. Start times come from the measured
release times (thread "Measure when each data source is released", 23 Dec 2026); tighten them after 10 Jan 2027.
Not here on purpose:
  - weather runs: providers keep the files for a day or more with their true file times, so a late GitHub start loses
    nothing;
  - EPEX website pages (bid curves, intraday): EPEX SPOT prohibits automated scraping of its website.

windows  list of (first check, last check); every = minutes between checks; needs = tokens that must be set;
timeout  minutes before a hanging check is stopped. In args: {today}, {tomorrow} = Zurich dates, {month} = yyyy-mm,
         {state} = a small state file of the job.
"""
JOBS = [
    dict(name="loadfc", script="collect_loadfc_seen.py", args=[], needs=["ENTSOE_TOKEN"],
         windows=[("05:00", "10:30")], every=5, timeout=10),
    dict(name="wsfc_snapshots", script="collect_fresh_runs.py", args=["tso"], needs=["ENTSOE_TOKEN"],
         windows=[("06:00", "19:00")], every=60, timeout=20),
    dict(name="swissgrid_tenders", script="collect_swissgrid_tenders.py", args=[], needs=[],
         windows=[("08:20", "08:40"), ("14:40", "15:05")], every=5, timeout=5),
    dict(name="jao_borders", script="collect_jao_borders.py", args=[], needs=["JAO_TOKEN"],
         windows=[("09:34", "10:20")], every=2, timeout=5),
    dict(name="entsoe_borders", script="collect_entsoe_borders.py", args=["--watch", "{state}"], needs=["ENTSOE_TOKEN"],
         windows=[("09:36", "10:20")], every=2, timeout=8),
    dict(name="jao_core", script="collect_jao_core.py", needs=[],
         args=["--start", "{tomorrow}", "--end", "{tomorrow}", "--parts", "maxNetPos,maxExchanges,lta,finalPresolved"],
         windows=[("09:48", "10:20")], every=4, timeout=10),
    dict(name="exaa_entsoe", script="collect_entsoe_exaa.py", args=["{month}"], needs=["ENTSOE_TOKEN"],
         windows=[("10:20", "12:15")], every=3, timeout=8),
    dict(name="exaa_site", script="collect_exaa_site.py", args=[], needs=[],
         windows=[("10:20", "12:15")], every=5, timeout=5),
    dict(name="sdac", script="collect_entsoe_exaa.py", args=["--sdac", "{month}"], needs=["ENTSOE_TOKEN"],
         windows=[("12:40", "13:40")], every=3, timeout=8),
]
