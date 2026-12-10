"""D3D12 against Vulkan from one exe: one table of image difference and timings per scene
(roadmap "D3D12 phase-out", phase 0).

    python tools/backend_compare.py [--exe PATH] [--scenes a,b,... | --all] [--size 960x600]
                                    [--frames 256] [--spp 4] [--rr] [--out DIR] [--timeout S]

Each scene renders on both renderers with the same switches: raw accumulation (no denoiser,
scale 1), `--no-vsync`, the display pinned (auto exposure and the Eyes look off) and the clock
frozen at t = 0 (`--time 0`, so physics and animated scenes match). The EXR captures are
compared with the oracle's statistical test (tools/oracle.py: the image means within --z
standard errors or --floor, and no 8 x 8 block off), plus the RMSE x1000 of compressed
luminance l/(1+l) between the two. Timings are the RENDER_OK means (frames 10 on), so --frames
should stay >= 200 for them to mean anything. `backend=` on RENDER_OK confirms which renderer
ran; a run that reports the wrong one fails.

--rr adds a second run per backend with DLSS Ray Reconstruction at the scene's own settings, for
its timings only (RR output is not compared: its noise is not independent between runs). It uses
--require-rr, so an RR that fails to start shows as nan instead of the native denoiser's time.

Default list: perf-history presets 0, 13, 17 and 21, Sponza, stylised-forest, glass-of-water,
fairy-lights, one BDPT scene (veach-ajar), one photon-mapping scene (cornell-caustic with
integrator 2), one spectral scene (blackbody-forge) and one HDRI scene (hdri-noon-spheres).
Sponza and the HDRI scene need tools/fetch_assets.ps1. Exits 1 if any scene fails.

--all takes every scene file of every pack folder instead (each scenes/<pack>/ with a pack.json;
each scene at its own settings and integrator; the self-test's catalogue), by path. A run that
takes longer than --timeout seconds fails its scene (its whole process tree is killed). --set
key=json goes to both renderers for every scene. A failed run's full output is kept beside its
capture as <scene>.<backend>.log, and the table shows its panic line when there is one.

Scenes in PINNED are compared with switches that take out a difference below our code (engine-notes
"D3D12 phase-out", image parity): sponza-cloth reads its textures at mip 0, since the GPU's mip
and anisotropic filtering return slightly different texels through D3D12 and Vulkan from the same
images, sampler and gradients, which its near curtain, seen edge-on, turns into a 4 % block.
--no-pin compares them as shipped (the re-check after a driver update).
"""
import argparse
import glob
import os
import re
import signal
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import exr  # noqa: E402
from oracle import LUM, test  # noqa: E402

BACKENDS = ('d3d12', 'vulkan')
# name: extra switches (a scene name, or a preset, plus anything that picks the integrator)
DEFAULT = {
    'preset:0': [],
    'preset:13': [],
    'preset:17': [],
    'preset:21': [],
    'sponza': [],
    'stylised-forest': [],
    'glass-of-water': [],
    'fairy-lights': [],
    'veach-ajar': [],                                  # BDPT (the scene's own integrator 1)
    'cornell-caustic': ['--set', 'integrator=2'],      # photon mapping
    'blackbody-forge': [],                             # spectral path tracing
    'hdri-noon-spheres': [],                           # HDRI environment
}
# scene stem: switches for the comparison only (see the docstring)
PINNED = {
    'sponza-cloth': ['--set', 'lod0_textures=true'],
}
FIELDS = ('gpu_ms_mean', 'trace_ms_mean', 'reconstruct_ms_mean', 'frame_ms_mean')


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def catalogue(root):
    """Every scene file of every pack folder (a scenes/ folder with a pack.json), as paths
    relative to the repo root."""
    packs = sorted(os.path.basename(os.path.dirname(p))
                   for p in glob.glob(os.path.join(root, 'scenes', '*', 'pack.json')))
    return [f'scenes/{pack}/{f}' for pack in packs
            for f in sorted(os.listdir(os.path.join(root, 'scenes', pack)))
            if f.endswith('.json') and f != 'pack.json']


def scene_args(name):
    if name.startswith('preset:'):
        return ['--preset', name[7:]]
    return ['--scene', os.path.join(ROOT, name) if name.endswith('.json') else name]


def stem_of(name):
    return os.path.splitext(os.path.basename(name))[0] if name.endswith('.json') else name.replace(':', '-')


def kill_tree(proc):
    """Kills `proc` and every process it started (its own process group on Linux)."""
    if os.name == 'nt':
        subprocess.run(['taskkill', '/T', '/F', '/PID', str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def run(cmd, timeout=None):
    if os.name == 'nt':
        group = {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)}
    else:
        group = {'start_new_session': True}
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **group)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        try:
            # Bounded: a child that inherited the pipes and outlived the kill can't hang the run.
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        return -1, f'timed out after {timeout} s'
    return proc.returncode, out + err


def failure(out):
    """The line that says why a run failed: its panic message if it has one, else its last line."""
    lines = out.strip().splitlines()
    return next((l for l in lines if 'panicked' in l), lines[-1] if lines else '(no output)')


def timings(out, backend):
    line = next((l for l in out.splitlines() if l.startswith('RENDER_OK')), None)
    if line is None:
        return None, 'no RENDER_OK: ' + (out.strip().splitlines() or ['(no output)'])[-1][:120]
    ran = re.search(r'backend=(\w+)', line)
    if not ran or ran.group(1) != backend:
        return None, f'asked for {backend}, RENDER_OK says {ran.group(1) if ran else "nothing"}'
    return {k: float(m.group(1)) for k in FIELDS if (m := re.search(k + r'=([\d.]+)', line))}, ''


def compressed(a):
    lum = a[..., :3] @ LUM
    return lum / (1 + lum)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--exe', default=os.path.join('target', 'validation', 'release', 'caustica.exe'))
    p.add_argument('--scenes', help='comma-separated; preset:N, a scene name or a path (default: the fixed list)')
    p.add_argument('--all', action='store_true', help='every scene file of every pack folder')
    p.add_argument('--timeout', type=float, default=900, help='seconds per run before the scene fails')
    p.add_argument('--set', action='append', default=[], help='key=json for both renderers (repeatable)')
    p.add_argument('--no-pin', action='store_true', help="leave out PINNED's per-scene comparison switches")
    p.add_argument('--size', default='960x600')
    p.add_argument('--frames', type=int, default=256)
    p.add_argument('--spp', type=int, default=4)
    p.add_argument('--rr', action='store_true', help='also time each backend with Ray Reconstruction')
    p.add_argument('--z', type=float, default=4.0)
    p.add_argument('--floor', type=float, default=0.002)
    p.add_argument('--out', default=os.path.join('captures', 'backend-compare'))
    a = p.parse_args()
    # A relative path fails in subprocess on Windows unless the cwd is the repo root.
    a.exe = os.path.abspath(a.exe)
    w, h = a.size.split('x')
    os.makedirs(a.out, exist_ok=True)
    common = ['--headless', '--no-vsync', '--width', w, '--height', h, '--time', '0',
              '--set', 'auto_exposure=false', '--set', 'eyes=false']
    for kv in a.set:
        common += ['--set', kv]
    header = f'{"scene":20} {"D3D12/VK":>8} {"z":>6} {"worst blk":>9} {"rmse":>6}  ' + \
             '  '.join(f'{b + " gpu/trace":>17}' for b in BACKENDS)
    if a.rr:
        header += '  ' + '  '.join(f'{b + " RR gpu":>12}' for b in BACKENDS)
    print(header, flush=True)
    if a.all and a.scenes:
        print('note: --all given, so --scenes is ignored', file=sys.stderr)
    names = catalogue(ROOT) if a.all \
        else [s for s in (a.scenes or ','.join(DEFAULT)).split(',') if s]
    failed = 0
    for name in names:
        stem = label = stem_of(name)
        extra = DEFAULT.get(name, []) + ([] if a.no_pin else PINNED.get(stem, []))
        if not name.endswith('.json'):
            label = name
        images, times, why = {}, {}, ''
        for b in BACKENDS:
            path = os.path.join(a.out, f'{stem}.{b}.exr')
            code, out = run([a.exe, f'--{b}', *scene_args(name), *common, *extra, '--no-rr', '--raw',
                             '--scale', '1', '--spp', str(a.spp), '--samples', str(a.frames * a.spp),
                             '--frames', str(a.frames), '--capture', path], a.timeout)
            t, err = timings(out, b) if code == 0 else (None, f'exit {code}: ' + failure(out)[:110])
            if t is None:
                with open(os.path.join(a.out, f'{stem}.{b}.log'), 'w', encoding='utf-8') as f:
                    f.write(out)
                why = f'{b}: {err}'
                break
            times[b] = t
            images[b] = exr.read(path)
            if a.rr:
                code, out = run([a.exe, f'--{b}', *scene_args(name), *common, *extra, '--require-rr',
                                 '--frames', str(a.frames), '--capture', os.path.join(a.out, f'{stem}.{b}.rr.png')], a.timeout)
                t, err = timings(out, b) if code == 0 else (None, f'exit {code}')
                times[b]['rr_gpu_ms_mean'] = t['gpu_ms_mean'] if t else float('nan')
        if why:
            print(f'{label:20} FAILED  {why}', flush=True)
            failed += 1
            continue
        g, v = images['d3d12'], images['vulkan']
        if g.shape != v.shape:
            print(f'{label:20} FAILED  image sizes differ: {g.shape} against {v.shape}', flush=True)
            failed += 1
            continue
        ratio, z, (bz, br, _at), bad = test(g[..., :3], v[..., :3], 8, a.z, a.floor)
        rmse = np.sqrt(((compressed(g) - compressed(v)) ** 2).mean()) * 1000
        failed += bad
        row = f'{label:20} {ratio:8.4f} {z:6.2f} {br:9.4f} {rmse:6.2f}  ' + '  '.join(
            f'{times[b]["gpu_ms_mean"]:8.2f}/{times[b].get("trace_ms_mean", float("nan")):<8.2f}' for b in BACKENDS)
        if a.rr:
            row += '  ' + '  '.join(f'{times[b]["rr_gpu_ms_mean"]:12.2f}' for b in BACKENDS)
        print(row + ('  FAIL' if bad else '  ok'), flush=True)
    print(f'{len(names) - failed} of {len(names)} scenes pass')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
