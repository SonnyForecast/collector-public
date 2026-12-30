#!/usr/bin/env python3
"""Read and write single files of the data repository through the Hub API (no clone: a job that touches a few small
files does not need the whole dataset).

    python hub_files.py pull <pattern> [...]     # files matching the glob patterns -> DATA_ROOT; remembers their hashes
    python hub_files.py push "<message>"         # commits the files under DATA_ROOT/data that are new or changed
The commit names the version the pull saw, file by file: if another job changed one of these files in between, the push
stops with an error instead of overwriting it. Only works with the data backend "hf" (file DATA_BACKEND)."""
import fnmatch
import hashlib
import json
import os
import random
import sys
import time
from pathlib import Path

REPO = os.environ.get("HF_DATA_REPO", "SonnyCrockettWeather/hpfc-data")
ROOT = Path(os.environ["DATA_ROOT"])
STATE = ROOT / ".hub_state.json"


def retry(fn, what):
    for i in range(6):
        try:
            return fn()
        except Exception as e:          # 429 / network: wait past the 5-min window
            if i == 5:
                raise
            w = 45 * (i + 1) + random.randint(0, 45)
            print(f"{what}: try {i + 1} failed ({type(e).__name__}), retry in {w}s", flush=True)
            time.sleep(w)


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def tree(api, folders):
    """{path: blob id} of the files directly in these folders."""
    from huggingface_hub.errors import EntryNotFoundError
    out = {}
    for d in sorted(folders):
        def ls(d=d):
            try:
                return [x for x in api.list_repo_tree(REPO, d, repo_type="dataset") if hasattr(x, "blob_id")]
            except EntryNotFoundError:
                return []                # folder does not exist yet
        out.update({x.path: x.blob_id for x in retry(ls, f"list {d}")})
    return out


def main():
    from huggingface_hub import CommitOperationAdd, HfApi, hf_hub_download
    api, mode = HfApi(), sys.argv[1]
    if mode == "pull":
        pats = sys.argv[2:]
        t = tree(api, {p.rsplit("/", 1)[0] for p in pats})
        want = [p for p in t if any(fnmatch.fnmatch(p, q) for q in pats)]
        for p in want:
            retry(lambda p=p: hf_hub_download(REPO, p, repo_type="dataset", local_dir=ROOT), p)
        STATE.write_text(json.dumps({"blobs": t, "sha": {p: sha(ROOT / p) for p in want}}))
        print(f"pulled {len(want)} files"); return 0
    st = json.loads(STATE.read_text())
    ch = [p for p in sorted(str(x.relative_to(ROOT)) for x in (ROOT / "data").rglob("*") if x.is_file())
          if st["sha"].get(p) != sha(ROOT / p)]
    if not ch:
        print("nothing new"); return 0
    ops = lambda: [CommitOperationAdd(path_in_repo=p, path_or_fileobj=str(ROOT / p)) for p in ch]  # noqa: E731

    def commit():
        head = api.repo_info(REPO, repo_type="dataset").sha
        cur = tree(api, {p.rsplit("/", 1)[0] for p in ch})
        moved = [p for p in ch if cur.get(p) != st["blobs"].get(p)]
        if moved:
            if all(cur.get(p) and _same(p) for p in ch):
                return "already stored"      # an earlier try went through although its answer was lost
            print(f"::error::{len(moved)} file(s) changed by another job since the pull, nothing pushed"); sys.exit(1)
        api.create_commit(REPO, ops(), commit_message=sys.argv[2], repo_type="dataset", parent_commit=head)
        return "pushed"

    def _same(p):
        f = hf_hub_download(REPO, p, repo_type="dataset", local_dir=ROOT / ".check", force_download=True)
        return sha(f) == sha(ROOT / p)

    print(retry(commit, "commit"), len(ch), "files:", ", ".join(ch)); return 0


if __name__ == "__main__":
    sys.exit(main())
