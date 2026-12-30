"""Benchmarks a fixed set and appends the means to captures/perf-history.csv, keyed by commit,
then plots the history to captures/perf-history.png. Run it after each change that may cost time:

    python tools/perf_history.py [--exe PATH] [--frames 200] [--backend d3d12|vulkan]

Set: presets 0 (Classic), 13 (bunny), 17 (mirror corridor), 21 (neon) and the Sponza mesh scene
(textured, alpha-tested foliage; needs tools/fetch_assets.ps1) at 1440 x 900, 4 spp, no VSync,
each with DLSS Ray Reconstruction and with the native denoiser. The "preset" column holds the
preset number or the scene name. The commit column reads `<hash>@<backend>` (the renderer RENDER_OK
reports), so the two renderers plot as separate points. A run the CPU traced stops the tool, and one
whose RR did not start is left out (it would file the native denoiser's time as RR's).
"""
import argparse
import csv
import datetime
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from caustica_run import Rejected, measured  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CSV = ROOT / "captures" / "perf-history.csv"
SETS = {"0": ["--preset", "0"], "13": ["--preset", "13"], "17": ["--preset", "17"], "21": ["--preset", "21"],
        "sponza": ["--scene", "sponza"]}
MODES = {"rr": ["--rr"], "native": ["--no-rr"]}


def run(exe, preset, mode, frames, backend=None):
    """(gpu ms, frame ms, renderer), or None when RR was asked for and did not run."""
    try:
        f = measured([exe, *([f"--{backend}"] if backend else []), "--headless", "--frames", str(frames), "--no-vsync",
                      "--width", "1440", "--height", "900", "--spp", "4", *SETS[preset], *MODES[mode]], backend, ROOT)
    except Rejected as e:
        raise SystemExit(f"preset {preset} {mode} failed: {e}")
    if mode == "rr" and f.get("rr") != "true":
        return None
    return float(f["gpu_ms_mean"]), float(f["frame_ms_mean"]), f.get("backend", "")


def plot():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    rows = list(csv.DictReader(CSV.open(encoding="utf-8")))
    commits = list(dict.fromkeys(r["commit"] for r in rows))
    fig, ax = plt.subplots(figsize=(10, 5))
    for preset in SETS:
        for mode, style in (("rr", "-"), ("native", "--")):
            pts = [(commits.index(r["commit"]), float(r["gpu_ms_mean"])) for r in rows
                   if r["preset"] == preset and r["mode"] == mode]
            if pts:
                name = preset if not preset.isdigit() else f"preset {preset}"
                ax.plot(*zip(*pts), style, marker="o", label=f"{name} {mode}")
    ax.set_xticks(range(len(commits)), commits, rotation=45, ha="right", fontsize=8)
    ax.set_ylabel("GPU ms per frame (mean)")
    ax.set_title("Caustica performance history (1440x900, 4 spp)")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8, ncol=2)
    fig.tight_layout()
    fig.savefig(CSV.with_suffix(".png"), dpi=110)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", default=str(ROOT / "target" / "release" / "caustica.exe"))
    ap.add_argument("--frames", type=int, default=200)
    ap.add_argument("--backend", choices=["d3d12", "vulkan"], help="renderer: d3d12 or vulkan (default: the exe's own, D3D12 on Windows, Vulkan on Linux)")
    a = ap.parse_args()
    commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "--", "src", "shaders", "bridge"],
                           capture_output=True, text=True).stdout.strip()
    if dirty:
        commit += "+"
    CSV.parent.mkdir(parents=True, exist_ok=True)
    new = not CSV.exists()
    with CSV.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["date", "commit", "preset", "mode", "gpu_ms_mean", "frame_ms_mean"])
        for preset in SETS:
            for mode in MODES:
                result = run(a.exe, preset, mode, a.frames, a.backend)
                if result is None:
                    print(f"{preset:>6} {mode:6} skipped: Ray Reconstruction did not run")
                    continue
                gpu, frame, ran = result
                print(f"{preset:>6} {mode:6} gpu {gpu:6.2f} ms  frame {frame:6.2f} ms")
                # Tagged with the renderer RENDER_OK reports (builds before 2026-11-17 print none).
                w.writerow([datetime.date.today().isoformat(), commit + (f"@{ran}" if ran else ""), preset, mode, gpu, frame])
    plot()
    print(f"history: {CSV}  plot: {CSV.with_suffix('.png')}")


if __name__ == "__main__":
    main()
