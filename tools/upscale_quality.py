"""Upscaler comparison on the Classic preset at 1280x720 output, render scale 0.5.

For each upscaler (and native 100% and DLSS RR as references) it renders a still camera
(160 frames) and the last frame of a 124-frame orbit (2 spp per frame, see motion_error.py),
then scores the linear HDR output against a 16,384-spp full-resolution reference:

- RMSE x1000 of compressed luminance l/(1+l)
- the same RMSE without a 4-pixel rim around the light (luminance > 2). DLSS and XeSS blend
  such extreme HDR edges differently from a linear box filter; that rim (under 1% of the
  image) otherwise dominates their score
- RMSE after a 5x5 blur (bias, smearing)
- edge sharpness: gradient energy relative to the reference (1.0 = as sharp, <1 blurry)

Usage, from the repo root:  python tools/upscale_quality.py --exe target/validation/release/caustica.exe [--backend d3d12|vulkan]

A case is scored only when RENDER_OK says its upscaler ran (`upscaler=`): one that can't run falls
back to bicubic, or RR to the native denoiser, and is then reported as skipped, with or without
--backend (FSR on Vulkan, which has no Vulkan path). With --backend vulkan the default output
folder is captures/upscale-vulkan, so each renderer keeps its own references; a reference another
renderer made is refused.
"""
import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exr  # noqa: E402
from caustica_run import FellBack, capture, same_renderer  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
# name: (switches, the upscaler= RENDER_OK must report)
CASES = {
    "native 100% (no upscale)": (["--no-rr", "--scale", "1"], "none"),
    "bilinear": (["--no-rr", "--set", 'upscaler="bilinear"'], "bilinear"),
    "bicubic": (["--no-rr", "--set", 'upscaler="bicubic"'], "bicubic"),
    "DLSS SR": (["--no-rr", "--set", 'upscaler="dlss"'], "dlss"),
    "FSR": (["--no-rr", "--set", 'upscaler="fsr"'], "fsr"),
    "XeSS": (["--no-rr", "--set", 'upscaler="xess"'], "xess"),
    "DLSS RR": (["--rr"], "rr"),
}


BACKEND = None  # --backend


def render(exe, out, extra, upscaler):
    command = [exe, *([f"--{BACKEND}"] if BACKEND else []), "--preset", "0", "--headless", "--width", "1280", "--height", "720",
               "--scale", "0.5", *extra, "--set", "auto_exposure=false", "--set", "eyes=false"]
    return capture(command, out, BACKEND, ROOT, upscaler)


def compressed(a):
    lum = a @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    return lum / (1 + lum)


def blur(x):
    p = np.pad(x, 2, mode="edge")
    return sum(p[i:i + x.shape[0], j:j + x.shape[1]] for i in range(5) for j in range(5)) / 25


def gradient_energy(x):
    return np.abs(np.diff(x, axis=0)).mean() + np.abs(np.diff(x, axis=1)).mean()


def main():
    global BACKEND
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--exe", type=Path, default=ROOT / "target/release/caustica.exe")
    parser.add_argument("--out", type=Path, default=ROOT / "captures/upscale")
    parser.add_argument("--backend", choices=["d3d12", "vulkan"], help="renderer: d3d12 or vulkan (default: the exe's own, D3D12 on Windows, Vulkan on Linux)")
    args = parser.parse_args()
    out = args.out.resolve()
    if args.backend:
        BACKEND = args.backend
        if args.out == parser.get_default("out"):
            out = out.with_name(f"{out.name}-{args.backend}")
    out.mkdir(parents=True, exist_ok=True)
    exe = args.exe.resolve()
    references, ref_paths = {}, []
    for name, yaw in [("still", "0"), ("orbit", "14.75")]:
        path = out / f"ref_{name}.exr"
        if not path.exists():
            render(exe, path, ["--scale", "1", "--no-rr", "--raw", "--frames", "1024", "--spp", "16", "--samples", "16384",
                               "--set", "sobol=false", "--set", f"yaw={yaw}"], "none")
        ref_paths.append(path)
        reference = exr.read(path)
        rim = reference @ np.array([0.2126, 0.7152, 0.0722], np.float32) > 2
        for _ in range(4):
            rim = rim | np.roll(rim, 1, 0) | np.roll(rim, -1, 0) | np.roll(rim, 1, 1) | np.roll(rim, -1, 1)
        references[name] = (compressed(reference), ~rim)
    print(f"{'':26} {'still: RMSE / no light rim / blurred / sharpness':50} orbit: same")
    for case, (extra, upscaler) in CASES.items():
        line = f"{case:26}"
        for name, motion in [("still", ["--frames", "160"]), ("orbit", ["--frames", "124", "--orbit-test", "--spp", "2"])]:
            slug = case.split(" ")[0].lower() + ("_rr" if case == "DLSS RR" else "")
            path = out / f"{name}_{slug}.exr"
            try:
                fields = render(exe, path, [*extra, *motion], upscaler)
            except FellBack as e:
                line = f"{case:26} skipped: {e}"
                break
            while ref_paths:  # once, on the first run
                same_renderer(ref_paths.pop(), fields)
            r, keep = references[name]
            c = compressed(exr.read(path))
            e = c - r
            line += (f" {np.sqrt((e ** 2).mean()) * 1000:7.2f} / {np.sqrt((e[keep] ** 2).mean()) * 1000:6.2f} / "
                     f"{np.sqrt((blur(e) ** 2).mean()) * 1000:6.2f} / {gradient_energy(c) / gradient_energy(r):5.2f}         ")
        print(line)


if __name__ == "__main__":
    main()
