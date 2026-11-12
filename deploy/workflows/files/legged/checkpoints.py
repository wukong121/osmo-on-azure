"""Resume rsl_rl training from OSMO checkpoints (used by legged-train.yaml, runs in the Isaac Lab image).

  latest <logs_root>               Print "<iteration> <path>" of the newest model_<it>.pt under
                                   <logs_root> (all earlier segments), or "0 -". Fixes the stored
                                   iteration: rsl_rl's periodic saves record the iteration the
                                   segment started at, not <it>, so a plain resume would restart
                                   the iteration count.
  merge <logs_root> <out_dir>      Build one run folder for registration: the last segment (final
                                   checkpoint, params, exported ONNX) plus the TensorBoard event
                                   files of every segment, and train_meta.json (segments, resumes).

Layout: <logs_root>/<experiment>/<timestamp run>/model_<it>.pt; each (re)start of the train task
adds a run folder (a "segment"). OSMO's task checkpoint uploads <logs_root> periodically and the
next attempt downloads it as an input.
"""
import json
import re
import shutil
import sys
from pathlib import Path

PAT = re.compile(r"model_(\d+)\.pt$")


def checkpoints(root: Path) -> list[tuple[int, Path]]:
    found = [(int(m.group(1)), p) for p in root.rglob("model_*.pt") if (m := PAT.search(p.name))]
    return sorted(found, key=lambda x: (x[0], x[1].stat().st_mtime))


def latest(root: Path) -> None:
    found = checkpoints(root)
    if not found:
        print("0 -")
        return
    it, path = found[-1]
    import torch

    d = torch.load(path, map_location="cpu", weights_only=False)
    if d.get("iter") != it:
        d["iter"] = it
        torch.save(d, path)
    print(f"{it} {path}")


def merge(root: Path, out: Path) -> None:
    found = checkpoints(root)
    if not found:
        raise SystemExit(f"no checkpoints under {root}")
    final_it, final = found[-1]
    segments = sorted({p.parent for _, p in found} | {e.parent for e in root.rglob("events.out.tfevents.*")})
    shutil.copytree(final.parent, out, dirs_exist_ok=True)
    for seg in segments:
        if seg == final.parent:
            continue
        for ev in seg.glob("events.out.tfevents.*"):
            shutil.copy2(ev, out / ev.name)
    starts = []
    for seg in segments:
        its = sorted(int(m.group(1)) for p in seg.glob("model_*.pt") if (m := PAT.search(p.name)))
        starts.append({"run": seg.name, "first_checkpoint": its[0] if its else None,
                       "last_checkpoint": its[-1] if its else None})
    meta = {"iterations": final_it, "segments": len(segments), "resumes": len(segments) - 1,
            "segment_runs": starts}
    (out / "train_meta.json").write_text(json.dumps(meta, indent=2))
    print(json.dumps(meta, indent=2))


if __name__ == "__main__":
    cmd, *args = sys.argv[1:]
    if cmd == "latest":
        latest(Path(args[0]))
    elif cmd == "merge":
        merge(Path(args[0]), Path(args[1]))
    else:
        raise SystemExit(__doc__)
