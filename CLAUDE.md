# CLAUDE.md – collector-public

**This repository is public.** It holds only the collectors' code and workflows. Every collected file is pushed to
the private repository `SonnyForecast/HPFC-data` (decided 1 Dec 2026; reasons and licences in the claude.ai project
"Perso/Spot Forecast", `claude/data-licences.md`) — and from the cut-over on 31 Dec 2026, 20:00 UTC, to the
**private** Hugging Face dataset `SonnyCrockettWeather/hpfc-data` (never make it public). Each workflow checks out
HPFC-data and runs its `tools/hf_data.sh` right after: HPFC-data's file `DATA_BACKEND` (`github` / `hf`) decides where
the data is read and pushed; the collect and push steps are the same either way. A new workflow that touches the data
must have that step too (secret `HF_TOKEN`).

## Rules
- **No data in this repo.** No CSV / JSON / Parquet / GZ / ZIP / NetCDF / GRIB files with collected values, no
  notebooks with outputs. Configuration files are allowed in config folders only (today: `ring/` point lists); list a
  new config folder in `.github/workflows/no_data_check.yml` in the same commit.
- **No secrets.** Tokens live in GitHub secrets (`gh secret set <NAME> -R SonnyForecast/collector-public`); never in
  code, commits, workflow inputs or logs.
- **Logs are public too:** print counts, date ranges and status only — never data values, URLs with tokens, or
  response bodies.
- **Who pushes:** only chats whose task is data collection (the user grants push access per chat). Data is written to
  HPFC-data by the workflows, not by hand; one-off clean-ups there only by a chat the user names.
- **Shared collectors:** extend an existing collector with an option rather than copying it; defaults must keep the
  existing output unchanged. `git pull --rebase` before every push (several chats work in parallel).
- **A green run is not proof of fresh data** (GFS, 1 Dec 2026): check the age of the last stored record after
  changing a collector.
- Commit messages short and factual. `.pyc` / `__pycache__` are ignored.
