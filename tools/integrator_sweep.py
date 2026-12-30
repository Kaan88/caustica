"""Renders every scene file with path tracing, BDPT and photon mapping and lists the scenes
where the integrators' mean colours disagree (a quick way to find what BDPT or photon
mapping get wrong). Usage: python tools/integrator_sweep.py EXE OUTDIR [frames]

All three render with a 1-pixel box filter (BDPT and photon mapping used only that until
2026-11-05; they now take the path tracer's filter too): the path tracer's default Blackman-Harris weights don't sum to exactly 1 over the pixel grid, which moved
image means at small bright lights and suns by up to 10% (the old dusk "gap"; 2026-11-04,
tools/oracle.py). Means are over the whole image. A run that
fails, or that the CPU traced (caustica_run.py), is listed as failed and the exit code is 1."""
import glob
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import exr  # noqa: E402
from caustica_run import Rejected, capture  # noqa: E402


def main():
    exe, out = os.path.abspath(sys.argv[1]), sys.argv[2]
    frames = sys.argv[3] if len(sys.argv) > 3 else "100"
    os.makedirs(out, exist_ok=True)
    rows, failed = [], 0
    for scene in sorted(glob.glob("scenes/builtin/*.json")):
        if scene.endswith("pack.json"):
            continue
        name = os.path.splitext(os.path.basename(scene))[0]
        means = []
        for i in range(3):
            path = os.path.join(out, f"{name}_{i}.exr")
            try:
                capture([exe, "--headless", "--frames", frames, "--width", "240", "--height", "135",
                         "--scene", scene, "--no-rr", "--raw", "--set", f"integrator={i}",
                         "--set", "pixel_filter=0", "--set", "filter_width=1",
                         "--set", "auto_exposure=false", "--set", "eyes=false"], path)
            except Rejected as e:
                print(f"{name} integrator {i} failed: {str(e)[:300]}", file=sys.stderr)
                failed += 1
                means.append(None)
                continue
            means.append(exr.read(path).reshape(-1, 3).mean(axis=0))
        pt = means[0]
        for i, label in ((1, "bdpt"), (2, "photon")):
            m = means[i]
            if pt is None or m is None:
                rows.append((9.99, name, label, "render failed"))
                continue
            rel = abs(m - pt).max() / max(pt.max(), 1e-6)
            # A mean that is not finite would sort and compare as anything.
            rows.append((rel if np.isfinite(rel) else 9.99, name, label, f"pt {pt.round(4)} {label} {m.round(4)}"))
    rows.sort(reverse=True)
    for rel, name, label, info in rows:
        if rel > 0.05:
            print(f"{rel*100:6.1f}%  {name:32s} {label:7s} {info}")
    print(f"{sum(r[0] > 0.05 for r in rows)} of {len(rows)} comparisons differ by more than 5%")
    if failed or not rows:
        sys.exit(f"{failed} runs failed" if failed else "no scenes: run it from the repo root")


if __name__ == "__main__":
    main()
