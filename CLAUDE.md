# CLAUDE.md – collector-public

**This repository is public.** It holds only the data collectors' code and workflows. Collected files are pushed to
private storage, never to this repository. Each workflow checks out the data repository and runs its
`tools/hf_data.sh` right after; the file `DATA_BACKEND` (`github` / `hf`) there decides where the data is read and
pushed, and the collect and push steps are the same either way. A new workflow that touches the data must have that
step too (secret `HF_TOKEN`).

## Rules
- **Collectors only.** No model or forecast code, results or project notes, in files, commit messages, branch names,
  pull requests or comments. Keep these texts neutral: what changed in the collector, nothing about why or for whom.
- **No private data in the Actions cache.** Caches of a public repository can be read through pull requests.
- **No data in this repo.** No CSV / JSON / Parquet / GZ / ZIP / NetCDF / GRIB files with collected values, no
  notebooks with outputs. Configuration files are allowed in config folders only (today: `ring/` point lists); list a
  new config folder in `.github/workflows/no_data_check.yml` in the same commit.
- **No secrets.** Tokens live in GitHub secrets (`gh secret set <NAME>`); never in
  code, commits, workflow inputs or logs.
- **Logs are public too:** print counts, date ranges and status only — never data values, URLs with tokens, or
  response bodies.
- **Who pushes:** only sessions whose task is data collection. Data is written by the workflows, not by hand.
- **Shared collectors:** extend an existing collector with an option rather than copying it; defaults must keep the
  existing output unchanged. `git pull --rebase` before every push.
- **A green run is not proof of fresh data**: check the age of the last stored record after
  changing a collector.
- Commit messages short and factual. `.pyc` / `__pycache__` are ignored.
