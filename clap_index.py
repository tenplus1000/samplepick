"""Local audio index for samplepick: one CLAP Music vector per sample, kept on this machine.

  python3 clap_index.py status
  python3 clap_index.py build --words 808 --type oneshot --limit 300   # add up to 300 not yet indexed
  python3 clap_index.py build --history --limit 500                     # samples already shown / saved first
  python3 clap_index.py near 71 --k 20 [--other-packs]                  # neighbours of list item 71

The model is Tactus's public CLAP Music checkpoint (openmirlab/larger_clap_music, pinned revision), run on
CPU from the weights already in the Hugging Face cache (local_files_only: nothing is downloaded, no audio
leaves the machine). Building and embedding a query need torch, so those run in the Tactus venv
(SAMPLEPICK_CLAP_PYTHON, default the python of ~/tactus/.venv; this file re-runs itself there). Searching only
needs numpy and works in any python.

The index grows in parts: every build writes one new data/clap/<space>/part-*.npz with the samples it
embedded (absolute path, size, mtime, vector), so a build can be stopped at any time and the next one skips
what is already there. A sample whose file changed (size or mtime) is embedded again; the newest part wins.
Files that could not be read are listed in failed.jsonl and skipped until they change.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

import platforms

HERE = Path(__file__).resolve().parent
MODEL_ID = "openmirlab/larger_clap_music"
REVISION = "8c4da9f9534fd039b70c4064b9e38da6f0580a46"
SPACE = f"{MODEL_ID}@{REVISION}"
SR = 48_000
MAX_SEC = 30.0          # a long loop is heard from its start: three CLAP windows
BATCH = 8
PYTHON = Path(os.environ.get("SAMPLEPICK_CLAP_PYTHON") or platforms.venv_python(Path.home() / "tactus" / ".venv")).expanduser()
QUERY_TIMEOUT = 240


def data_dir() -> Path:
    import samplepick as sp
    return sp.DATA


def index_dir() -> Path:
    return data_dir() / "clap" / SPACE.replace("/", "__").replace("@", "__")


# ---- reading the index (numpy only) ----

_CACHE = {"key": None, "paths": [], "vecs": None, "sig": {}, "pos": {}}


def _parts():
    d = index_dir()
    return sorted(d.glob("part-*.npz")) if d.is_dir() else []


def load() -> dict:
    """{"paths": [absolute path], "vecs": (n, 512) float32 unit rows, "sig": {path: "size:mtime"}, "pos": {path: row}}"""
    parts = _parts()
    key = tuple((str(p), p.stat().st_mtime_ns) for p in parts)
    if _CACHE["key"] == key:
        return _CACHE
    rows = {}
    for p in parts:  # oldest first: a later part replaces an earlier vector of the same sample
        try:
            z = np.load(p, allow_pickle=False)
            for path, sig, v in zip(z["paths"].tolist(), z["sigs"].tolist(), z["vecs"]):
                rows[path] = (sig, v)
        except (OSError, ValueError, KeyError):
            continue
    paths = list(rows)
    vecs = np.stack([rows[p][1] for p in paths]).astype(np.float32) if paths else np.zeros((0, 512), np.float32)
    _CACHE.update(key=key, paths=paths, vecs=vecs, sig={p: rows[p][0] for p in paths},
                  pos={p: i for i, p in enumerate(paths)})
    return _CACHE


def size() -> int:
    return len(load()["paths"])


def vector(path: str):
    ix = load()
    i = ix["pos"].get(path)
    return None if i is None else ix["vecs"][i]


def near(query, k: int = 150, keep=None, exclude=(), group=None, per_group=None) -> list[tuple[str, float]]:
    """The k indexed samples closest to `query` (a unit vector, or several averaged), best first.
    keep(path) -> bool filters candidates; `exclude` paths never come back; with group(path) -> key and
    per_group, at most that many come from one group (one pack can't fill the whole list)."""
    counts = {}
    ix = load()
    if not ix["paths"]:
        return []
    q = np.asarray(query, np.float32)
    if q.ndim == 2:
        q = q.mean(0)
    n = float(np.linalg.norm(q))
    if not n:
        return []
    sims = ix["vecs"] @ (q / n)
    out, skip = [], set(exclude)
    for i in np.argsort(-sims):
        p = ix["paths"][i]
        if p in skip or (keep and not keep(p)):
            continue
        if group and per_group:
            g = group(p)
            if counts.get(g, 0) >= per_group:
                continue
            counts[g] = counts.get(g, 0) + 1
        out.append((p, round(float(sims[i]), 3)))
        if len(out) >= k:
            break
    return out


def available() -> tuple[bool, str]:
    """Whether a query that needs the model can run (the index itself may still be searched)."""
    if not PYTHON.exists():
        return False, f"Missing CLAP interpreter: {PYTHON}"
    return True, ""


# ---- embedding a query from another python (subprocess into the Tactus venv) ----

def embed_query(texts=(), files=()) -> dict:
    """{"text": [vec...], "files": {file: vec}, "errors": {...}}; raises RuntimeError when the model can't run."""
    ok, why = available()
    if not ok:
        raise RuntimeError(why)
    r = subprocess.run([str(PYTHON), "-I", str(Path(__file__).resolve()), "_embed"],
                       input=json.dumps({"texts": list(texts), "files": [str(f) for f in files]}),
                       capture_output=True, text=True, timeout=QUERY_TIMEOUT)
    try:
        body = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError("CLAP: " + (r.stderr or r.stdout)[-300:])
    if "error" in body:
        raise RuntimeError("CLAP: " + body["error"])
    return body


# ---- the model side (runs inside the Tactus venv) ----

_MODEL = None


def model():
    global _MODEL
    if _MODEL is None:
        from tactus.listen.models import Clap
        _MODEL = Clap(model_id=MODEL_ID, revision=REVISION, local_files_only=True).load()
        assert _MODEL.space == SPACE, _MODEL.space
    return _MODEL


def read_audio(f: Path) -> np.ndarray:
    import soundfile as sf
    with sf.SoundFile(str(f)) as fh:
        sr = fh.samplerate
        a = fh.read(frames=int(MAX_SEC * sr), dtype="float32", always_2d=True)
    a = a.mean(1)
    if not len(a) or not np.any(a):
        raise ValueError("silent or empty")
    if sr != SR:
        from math import gcd
        from scipy.signal import resample_poly
        g = gcd(SR, sr)
        a = resample_poly(a, SR // g, sr // g).astype(np.float32)
    return a


def embed_files(files: list[Path]) -> tuple[list, dict]:
    """[(index in files, vector)], {index: error}"""
    got, errs, arrays = [], {}, []
    for i, f in enumerate(files):
        try:
            arrays.append((i, read_audio(f)))
        except Exception as e:  # unreadable format, broken file, silence
            errs[i] = f"{type(e).__name__}: {e}"[:200]
    if arrays:
        try:
            v = model().embed_audio([a for _, a in arrays], SR, batch_size=BATCH)["embeddings"]
            got = [(i, v[j]) for j, (i, _) in enumerate(arrays)]
        except Exception:
            for i, a in arrays:  # one bad file must not lose the batch
                try:
                    got.append((i, model().embed_audio(a, SR)["embeddings"][0]))
                except Exception as e:
                    errs[i] = f"{type(e).__name__}: {e}"[:200]
    return got, errs


def _embed_main():
    req = json.load(sys.stdin)
    try:
        out = {"text": [], "files": {}, "errors": {}}
        if req.get("texts"):
            out["text"] = model().embed_text(req["texts"])["embeddings"].tolist()
        files = [Path(f) for f in req.get("files") or []]
        got, errs = embed_files(files)
        out["files"] = {str(files[i]): v.tolist() for i, v in got}
        out["errors"] = {str(files[i]): e for i, e in errs.items()}
        print(json.dumps(out))
    except Exception as e:
        print(json.dumps({"error": f"{type(e).__name__}: {e}"[:500]}))


def _sig(f: Path) -> str:
    st = f.stat()
    return f"{st.st_size}:{st.st_mtime_ns}"


def _failed() -> dict:
    out = {}
    try:
        for ln in (index_dir() / "failed.jsonl").read_text().splitlines():
            try:
                r = json.loads(ln)
                out[r["path"]] = r.get("sig")
            except (ValueError, KeyError):
                pass
    except OSError:
        pass
    return out


def todo(scope: dict, history: bool, limit: int) -> list[tuple[str, Path]]:
    """Samples to embed next: not indexed (or changed) and not known to fail, in priority order."""
    import samplepick as sp
    import sample_judge
    ix, bad = load(), _failed()
    order = []
    if history:  # what the user has seen and saved first, in descending frequency
        st = sp.load_stats()
        order += sorted(st, key=lambda p: (-int(st[p].get("saved") or 0), -int(st[p].get("shown") or 0)))
    if scope or not history:
        order += [s["path"] for s in sample_judge.candidates(sp.DATA, scope)]
    out, seen = [], set()
    for p in order:
        if p in seen:
            continue
        seen.add(p)
        f = Path(p)
        try:
            sig = _sig(f)
        except OSError:
            continue
        if ix["sig"].get(p) == sig or bad.get(p) == sig:
            continue
        out.append((p, f))
        if len(out) >= limit:
            break
    return out


def build(scope: dict, history: bool, limit: int, chunk: int = 64, log=print) -> dict:
    """Embed up to `limit` samples, writing a part every `chunk` so an interrupted build keeps its work."""
    work = todo(scope, history, limit)
    d = index_dir()
    d.mkdir(parents=True, exist_ok=True)
    done = failed = 0
    t0 = time.time()
    for at in range(0, len(work), chunk):
        part = work[at:at + chunk]
        got, errs = embed_files([f for _, f in part])
        if got:
            name = d / f"part-{time.strftime('%Y%m%d-%H%M%S')}-{os.urandom(2).hex()}.npz"
            tmp = d / ("tmp-" + name.name)  # not part-*: a crash never leaves a half part in the index
            np.savez(tmp, paths=np.array([part[i][0] for i, _ in got]),
                     sigs=np.array([_sig(part[i][1]) for i, _ in got]),
                     vecs=np.stack([v for _, v in got]).astype(np.float32))
            tmp.replace(name)
        if errs:
            with (d / "failed.jsonl").open("a") as fh:
                for i, e in errs.items():
                    p, f = part[i]
                    try:
                        sig = _sig(f)
                    except OSError:
                        sig = None
                    fh.write(json.dumps({"path": p, "sig": sig, "error": e, "time": time.strftime("%Y-%m-%d %H:%M:%S")},
                                        ensure_ascii=False) + "\n")
        done += len(got)
        failed += len(errs)
        log(f"  {at + len(part)}/{len(work)}  indexed {done}, failed {failed}, {time.time() - t0:.0f}s")
    return {"indexed": done, "failed": failed, "seconds": round(time.time() - t0, 1), "total": size()}


def _in_tactus() -> bool:
    try:
        import torch  # noqa: F401
        import tactus.listen.models  # noqa: F401
        return True
    except ImportError:
        return False


def main(argv=None):
    sys.path.insert(0, str(HERE))
    ap = argparse.ArgumentParser(prog="clap_index")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("_embed")
    b = sub.add_parser("build")
    b.add_argument("--type", choices=["loop", "oneshot"])
    b.add_argument("--words", nargs="*")
    b.add_argument("--history", action="store_true", help="samples already shown or saved first")
    b.add_argument("--limit", type=int, default=200)
    n = sub.add_parser("near")
    n.add_argument("item", type=int, help="list number in the current conversation")
    n.add_argument("--k", type=int, default=20)
    n.add_argument("--other-packs", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "_embed":
        return _embed_main()
    if args.cmd == "build" and not _in_tactus():  # re-run inside the Tactus venv
        if not PYTHON.is_file() or Path(sys.executable).absolute() == PYTHON.absolute() or os.environ.get("SAMPLEPICK_CLAP_CHILD"):
            raise SystemExit("Install Tactus with the models extra and set SAMPLEPICK_CLAP_PYTHON to its interpreter")
        return subprocess.call([str(PYTHON), "-I", str(Path(__file__).resolve()), *(argv or sys.argv[1:])],
                               env={**os.environ, "SAMPLEPICK_CLAP_CHILD": "1"})
    if args.cmd == "status":
        print(json.dumps({"space": SPACE, "dir": str(index_dir()), "indexed": size(), "failed": len(_failed()),
                          "python": str(PYTHON), "python_ok": available()[0]}, ensure_ascii=False, indent=1))
    elif args.cmd == "build":
        scope = {k: v for k, v in (("type", args.type), ("words", args.words)) if v}
        print(json.dumps(build(scope, args.history, args.limit), ensure_ascii=False))
    elif args.cmd == "near":
        import samplepick as sp
        it = sp.get_item(args.item)
        if not it:
            raise SystemExit(f"not in the list: {args.item}")
        v = vector(it["path"])
        if v is None:
            raise SystemExit("this sample is not in the index yet")
        row = sp._index()["by_path"]
        pack = (row.get(it["path"]) or {}).get("pack")
        keep = (lambda p: (row.get(p) or {}).get("pack") != pack) if args.other_packs else None
        for p, s in near(v, args.k, keep, exclude=[it["path"]]):
            print(s, (row.get(p) or {}).get("pack"), "|", p.split("/")[-1])
    return 0


if __name__ == "__main__":
    sys.exit(main())
