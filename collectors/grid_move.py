"""Copy the weather grid folders from the main data dataset to their own private dataset (user, 22 Dec 2026: the
grids were 7.1 of 10 GB of SonnyCrockettWeather/hpfc-data) and check the copy file by file.

  python collectors/grid_move.py copy   --model gfs|ens   download one grid folder, upload it to the new dataset
  python collectors/grid_move.py verify                   compare path, size and LFS sha256 of every grid file

Paths stay the same (data/weather_fc/history_<model>_grid/<yyyy-mm>/<CC>.parquet), so readers only change the
repo id. The old copy is NOT deleted here. Logs: counts, sizes and times only."""
import os, sys, time, shutil
from pathlib import Path
from huggingface_hub import HfApi, snapshot_download
from huggingface_hub.hf_api import RepoFile
from huggingface_hub.errors import EntryNotFoundError, HfHubHTTPError

SRC = os.environ.get("GRID_SRC", "SonnyCrockettWeather/hpfc-data")
DST = os.environ.get("GRID_DST", "SonnyCrockettWeather/hpfc-weather-grid")
DIRS = {"gfs": "data/weather_fc/history_gfs_grid", "ens": "data/weather_fc/history_ens_grid"}


def files(api, repo, prefix):
    """{path: (size, sha256 or git blob id)} of every file under prefix."""
    out = {}
    try:
        for f in api.list_repo_tree(repo, path_in_repo=prefix, repo_type="dataset", recursive=True, expand=True):
            if isinstance(f, RepoFile):
                out[f.path] = (f.size, f.lfs.sha256 if f.lfs else f.blob_id)
    except EntryNotFoundError:          # folder not there (yet): no files
        pass
    return out


def copy(model):
    api = HfApi()
    d = DIRS[model]
    work = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / f"grid_{model}"
    shutil.rmtree(work, ignore_errors=True)
    t0 = time.time()
    snapshot_download(SRC, repo_type="dataset", allow_patterns=[f"{d}/**"], local_dir=work, max_workers=4)
    n = sum(1 for _ in work.rglob("*.parquet"))
    mb = sum(p.stat().st_size for p in work.rglob("*.parquet")) / 1e6
    print(f"{model}: downloaded {n} files, {mb:.0f} MB, {time.time() - t0:.0f} s", flush=True)
    shutil.rmtree(work / ".cache", ignore_errors=True)
    t1 = time.time()
    have = files(api, DST, d)                     # resume: months already complete in the copy are skipped
    months = sorted(p for p in (work / d).iterdir() if p.is_dir())
    done = 0
    for m in months:
        local = {f"{d}/{m.name}/{f.name}" for f in m.glob("*.parquet")}
        if local and local <= set(have):
            continue
        for k in range(6):                        # one commit per month; back off on HF 429 / server errors
            try:
                api.upload_folder(repo_id=DST, repo_type="dataset", folder_path=m, path_in_repo=f"{d}/{m.name}",
                                  commit_message=f"{model} grid {m.name} (copy from hpfc-data)")
                break
            except HfHubHTTPError as e:
                if k == 5:
                    raise
                code = getattr(e.response, "status_code", "?")
                print(f"{model} {m.name}: upload error {code}, retry {k + 1}", flush=True)
                time.sleep(60 * (k + 1))
        done += 1
        if done % 10 == 0:
            print(f"{model}: {done} months uploaded ({time.time() - t1:.0f} s)", flush=True)
    print(f"{model}: {done} of {len(months)} months uploaded in {time.time() - t1:.0f} s", flush=True)
    shutil.rmtree(work, ignore_errors=True)


def verify():
    api = HfApi()
    bad = 0
    for model, d in DIRS.items():
        a, b = files(api, SRC, d), files(api, DST, d)
        missing = sorted(set(a) - set(b))
        extra = sorted(set(b) - set(a))
        diff = sorted(p for p in set(a) & set(b) if a[p] != b[p])
        print(f"{model}: source {len(a)} files {sum(s for s, _ in a.values()) / 1e9:.2f} GB, copy {len(b)} files "
              f"{sum(s for s, _ in b.values()) / 1e9:.2f} GB; missing {len(missing)}, extra {len(extra)}, "
              f"different {len(diff)}", flush=True)
        for p in (missing + diff)[:10]:
            print("  ", p)
        bad += len(missing) + len(diff) + (len(a) == 0)
    print("VERIFY OK" if bad == 0 else f"VERIFY FAILED ({bad})")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1] == "copy":
        copy(sys.argv[sys.argv.index("--model") + 1])
    else:
        sys.exit(verify())
