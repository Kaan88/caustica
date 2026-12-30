"""GPU-vs-CPU oracle: renders scenes on the GPU (raw accumulation) and with the CPU reference
(src/reference/, an independent path tracer of the same model) and tests that they agree.

    python tools/oracle.py [--exe PATH] [--scenes a,b,...] [--integrator 0|1|2]
                           [--cpu-integrator 0|1|2|same] [--keep-filter] [--time T]
                           [--cpu-truth rows|all] [--cpu-set key=json] [--gpu-set key=json]
                           [--size 320x240] [--gpu-spp 1024] [--cpu-spp 512] [--out DIR]
                           [--blur-frame N [--fps 24]] [--backend d3d12|vulkan] [--reuse-cpu]

The test is statistical. d = GPU - CPU luminance per pixel; the scene structure cancels and
what is left is the noise of both renders, so the standard error of the image mean of d is
std(d) / sqrt(pixels) (pixels are independent samples). A scene fails when its mean differs by
more than --z standard errors AND by more than --floor relative (so a long render doesn't fail
on a 0.05% float difference), or when any block of an 8 x 8 grid does by more than --z + 1 and ten
times --floor (a localized bias that the whole-image mean hides), or when either image holds a
pixel that is not finite. Prints one line per scene, with a failing block if there is one, else
the block with the largest |z|; exits 1 if any failed.

With --time both sides render the scene as it stands at T seconds, frozen (reference::at_time:
tracks, the per-frame script, physics and cloth in fixed steps, the rotating camera). Without it
the GPU's physics and rotation run on the wall clock while the CPU's stay at t = 0, so those
scenes need --time.

With --blur-frame N both sides render frame N of a timeline export, motion blur included: the
GPU exports every frame of the timeline as EXR (`--turntable-timeline`, each pass one moment in
the shutter) and frame N is taken; the CPU renders `--reference-time N/fps` (reference::exposure,
the shutter's moments). --fps must be the scene's timeline rate.

With --cpu-truth the CPU renders the exact versions of the shortcuts it copies from the GPU (the
named rows of scene::Truth: roulette, firefly, floors, collisions, fog_cutoff, absorption_floor,
sdf_march, or all), so the ratio is the bias of the GPU's shortcut instead of zero by
construction; --cpu-set / --gpu-set give one side a setting the other keeps (e.g. --cpu-set
bounces=64 against the GPU's 6 measures the truncation).

Scenes the CPU reference refuses (reference::unsupported) are reported as SKIP; the CPU side
path-traces unless --cpu-integrator says otherwise (1: BDPT; 2: photon mapping, which takes the
GPU's --spp as its frame, so its bias matches only with --cpu-spp equal to --gpu-spp; same: the
GPU's --integrator; a scene file's integrator is overridden either way), and --rgb turns spectral off on both. With
--integrator other than 0 both sides take a 1-pixel box filter unless --keep-filter. Default list:
the scenes measured when the reference was written. --backend picks the GPU side's renderer (the
CPU side never uses one); with it the GPU capture's name carries the backend, so both renderers can
share one --out. A GPU run that the CPU traced instead (no ray tracing on the device), or that ran
on another renderer than --backend, fails its scene before its image is read. Each GPU run's
command and output go beside its capture as <capture>.log.

--reuse-cpu takes a CPU capture already in --out instead of rendering it again (the CPU reference
is deterministic), but only when its sidecar (<capture>.args.json, written after each CPU render)
matches: the same exe and scene file (by hash), the same switches (size, filter, spp, integrator,
time and every --set), the same CAUSTICA_* variables, and the capture itself unchanged since.
Otherwise it renders again. A reused capture's dropped count is not shown. A changed mesh, texture
or HDRI behind an unchanged scene file is not noticed.
"""
import argparse
import glob
import hashlib
import json
import os
import re
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import exr  # noqa: E402
from caustica_run import Rejected, check, failure, run  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LUM = np.array([0.2126, 0.7152, 0.0722], np.float32)
DEFAULT = ('preset:0,veach-mis,mirror-room,white-furnace,nighthawks,gem-display,aquarium,'
           'shape-material-matrix')


def scene_args(name):
    return ['--preset', name[7:]] if name.startswith('preset:') else ['--scene', name]


def bad_pixel(name, image):
    """Where the first pixel of `image` that is not finite is, in words; '' when all are."""
    bad = ~np.isfinite(image).all(axis=-1)
    if not bad.any():
        return ''
    y, x = np.argwhere(bad)[0]
    return f'{name} image: {bad.sum()} pixel(s) not finite, the first at x {x}, y {y}: {image[y, x]}'


def test(g, c, blocks, z_max, floor, names=('GPU', 'CPU')):
    """Whether `g` agrees with the reference `c`: (ratio, z, block, why). `block` is (z, ratio,
    (row, col)) of a failing block when there is one, else of the block with the largest |z|;
    `why` says what failed and is '' for a pass."""
    none = (float('nan'), float('nan'), None)
    if g.shape != c.shape:
        return *none[:2], none, f'image sizes differ: {names[0]} {g.shape}, {names[1]} {c.shape}'
    # A NaN makes every comparison below false, which would read as a pass.
    if why := bad_pixel(names[0], g) or bad_pixel(names[1], c):
        return *none[:2], none, why
    gl, cl = g @ LUM, c @ LUM
    d = gl - cl
    mean = cl.mean()
    se = d.std() / np.sqrt(d.size)
    z = d.mean() / max(se, 1e-12)
    rel = d.mean() / max(mean, 1e-12)
    # Finite pixels so bright that their squares overflow would read as z 0, a pass.
    if not np.isfinite([se, z, rel]).all():
        return 1 + rel, z, none, 'the statistics overflow (pixels too bright)'
    largest, failing = (0.0, 1.0, None), []
    h, w = d.shape
    for by in range(blocks):
        for bx in range(blocks):
            ys = slice(by * h // blocks, (by + 1) * h // blocks)
            xs = slice(bx * w // blocks, (bx + 1) * w // blocks)
            db, cb = d[ys, xs], cl[ys, xs]
            if cb.mean() <= 1e-4 * max(mean, 1e-12):
                continue
            bz = db.mean() / max(db.std() / np.sqrt(db.size), 1e-12)
            br = 1 + db.mean() / cb.mean()
            block = (bz, br, (by, bx))
            if abs(bz) > abs(largest[0]):
                largest = block
            # Every block meets both thresholds, not only the one with the largest |z|: a tiny
            # uniform offset has a huge z and would hide a block that is really off.
            if abs(bz) > z_max + 1 and abs(br - 1) > 10 * floor:
                failing.append(block)
    why = []
    if abs(z) > z_max and abs(rel) > floor:
        why.append(f'mean off {rel:+.2%}')
    if failing:
        why.append(f'{len(failing)} block(s) off')
    return 1 + rel, z, max(failing, key=lambda b: abs(b[0])) if failing else largest, ', '.join(why)


def sha256(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def scene_file(name):
    """The scene file behind `name` (a path or a file name), None for a preset or a title."""
    if os.path.isfile(name):
        return name
    found = glob.glob(os.path.join(ROOT, 'scenes', '*', glob.escape(name) + '.json'))
    return found[0] if len(found) == 1 else None


def made_from(exe_hash, name, args):
    """What a CPU capture depends on, for its sidecar."""
    scene = scene_file(name)
    hashed = 'a preset' if name.startswith('preset:') else sha256(scene) if scene else None
    return {'exe_sha256': exe_hash, 'scene_sha256': hashed, 'args': args,
            'env': {k: v for k, v in sorted(os.environ.items()) if k.startswith('CAUSTICA_')}}


def reusable(capture, made):
    """Whether `capture` is the unchanged image of a CPU render made from exactly `made`. Never
    for a scene whose file was not found (given by its title): an edit to it would go unnoticed."""
    if made['scene_sha256'] is None:
        return False
    try:
        with open(capture + '.args.json', encoding='utf-8') as f:
            return json.load(f) == {**made, 'capture_sha256': sha256(capture)}
    except (OSError, ValueError):
        return False


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--exe', default=os.path.join('target', 'validation', 'release', 'caustica.exe'))
    p.add_argument('--scenes', default=DEFAULT)
    p.add_argument('--integrator', type=int, default=0)
    p.add_argument('--cpu-integrator', default='0', help="the CPU's integrator: 0, 1, 2 or 'same'")
    p.add_argument('--keep-filter', action='store_true',
                   help="keep the scene's pixel filter for integrators other than 0")
    p.add_argument('--rgb', action='store_true', help='render spectral scenes in RGB on both sides')
    p.add_argument('--set', action='append', default=[], help='key=json for both sides (repeatable)')
    p.add_argument('--cpu-truth', default='', help='truth rows for the CPU side only (scene::Truth)')
    p.add_argument('--cpu-set', action='append', default=[], help='key=json for the CPU side only')
    p.add_argument('--gpu-set', action='append', default=[], help='key=json for the GPU side only')
    p.add_argument('--time', help='seconds on the timeline, frozen, for both sides')
    p.add_argument('--walk', action='store_true',
                   help='both sides start in walk mode: the standing walk avatar is drawn (put the '
                        'camera 0.62 above the floor with --set target/yaw/pitch/distance)')
    p.add_argument('--blur-frame', type=int, help='frame of a timeline export, motion-blurred')
    p.add_argument('--fps', type=int, default=24, help="the scene's timeline rate (--blur-frame)")
    p.add_argument('--size', default='320x240')
    p.add_argument('--gpu-spp', type=int, default=1024)
    p.add_argument('--cpu-spp', type=int, default=512)
    p.add_argument('--firefly', type=float, default=0.,
                   help='firefly clamp on both sides; biased by sample count, so the GPU then '
                        'renders one sample a frame and --gpu-spp should equal --cpu-spp')
    p.add_argument('--z', type=float, default=4.0)
    p.add_argument('--floor', type=float, default=0.002)
    p.add_argument('--out', default=os.path.join('captures', 'oracle'))
    p.add_argument('--strict', action='store_true',
                   help='a scene the CPU reference skips counts as a failure (tools/verify.ps1)')
    p.add_argument('--backend', choices=['d3d12', 'vulkan'],
                   help="the GPU side's renderer (default: the exe's own, D3D12 on Windows, Vulkan on Linux)")
    p.add_argument('--reuse-cpu', action='store_true',
                   help='use a CPU capture already in --out instead of rendering it again')
    a = p.parse_args()
    # A relative path fails in subprocess on Windows unless the cwd is the repo root.
    a.exe = os.path.abspath(a.exe)
    w, h = a.size.split('x')
    os.makedirs(a.out, exist_ok=True)
    # The exposure meter and the Eyes look are display-only, but no comparison may depend on them (E7).
    size = ['--width', w, '--height', h, '--set', 'auto_exposure=false', '--set', 'eyes=false']
    if a.rgb:
        size += ['--set', 'spectral=false']
    # BDPT and photon mapping used a box pixel filter until 2026-11-05 (they now take the path
    # tracer's); a wider filter moves the image mean at sharp bright edges (its shifts don't sum
    # to 1 over the grid), so they are still compared with a 1-pixel box on both sides.
    if a.integrator != 0 and not a.keep_filter:
        size += ['--set', 'pixel_filter=0', '--set', 'filter_width=1']
    for kv in a.set:
        size += ['--set', kv]
    if a.time is not None:
        size += ['--time', a.time]
    if a.walk:
        size += ['--walk']
    cpu_extra = ['--truth', a.cpu_truth] if a.cpu_truth else []
    for kv in a.cpu_set:
        cpu_extra += ['--set', kv]
    gpu_extra = [f'--{a.backend}'] if a.backend else []
    for kv in a.gpu_set:
        gpu_extra += ['--set', kv]
    exe_hash = sha256(a.exe)
    cpu_integrator = a.integrator if a.cpu_integrator == 'same' else int(a.cpu_integrator)
    if cpu_integrator != 0 and any(kv.replace(' ', '') in ('exact_glass=true', 'accurate=true') for kv in a.set + a.cpu_set + a.gpu_set):
        print('note: exact_glass is honoured by the CPU path tracer only; the CPU BDPT and photon mapping keep '
              'the blur model, so rough glass will differ (use --cpu-integrator 0)', file=sys.stderr)
    failed = 0
    print(f'{"scene":28} {"GPU/CPU":>8} {"z":>7}  worst block (ratio, z, row/col)')
    for name in [s for s in a.scenes.split(',') if s]:
        stem = name.replace(':', '-')
        cpu = os.path.join(a.out, stem + f'.cpu{cpu_integrator}.exr')
        gpu = os.path.join(a.out, stem + f'.gpu{a.integrator}' + (f'.{a.backend}' if a.backend else '') + '.exr')
        # The CPU reference path-traces by default, the judge for every GPU integrator.
        when = [] if a.blur_frame is None else ['--reference-time', str(a.blur_frame / a.fps)]
        per = 1 if a.firefly > 0 else 4
        # Photon mapping's bias depends on the frame (one photon map per --spp samples, a radius
        # shrinking per frame), so the CPU takes the GPU's frames: same --spp, and the same
        # frame count needs --cpu-spp equal to --gpu-spp.
        frames_cpu = ['--spp', str(per)] if cpu_integrator == 2 else []
        cpu_args = [*scene_args(name), *size, *when, *frames_cpu, *cpu_extra,
                    '--set', f'integrator={cpu_integrator}', '--set', f'firefly={a.firefly}', '--reference', str(a.cpu_spp)]
        made = made_from(exe_hash, name, cpu_args)
        if a.reuse_cpu and reusable(cpu, made):
            code, out = 0, ''
            print(f'{name:28} (reusing the CPU capture)', file=sys.stderr)
        else:
            # Gone first, so an interrupted render can't leave a record that vouches for it.
            if os.path.exists(cpu + '.args.json'):
                os.remove(cpu + '.args.json')
            code, out = run([a.exe, *cpu_args, '--capture', cpu])
            if code == 0:
                with open(cpu + '.args.json', 'w', encoding='utf-8') as f:
                    json.dump({**made, 'capture_sha256': sha256(cpu)}, f)
        if code != 0:
            print(f'{name:28} SKIP  {failure(out)[:200] if out.strip() else f"exit {code}"}')
            failed += a.strict
            continue
        # The path tracer's dropped NaN/Inf samples (audit B4), summed over the CPU render.
        m = re.search(r'dropped=(\d+)', out)
        dropped = f'  dropped={m.group(1)}' if m and int(m.group(1)) else ''
        frames = max(1, a.gpu_spp // per)
        if a.blur_frame is not None:
            # No dot: the export would take what follows it for an extension.
            folder = os.path.join(a.out, stem + '-frames')
            os.makedirs(folder, exist_ok=True)
            cmd = [a.exe, '--headless', *scene_args(name), *size, '--no-rr', '--raw',
                   '--scale', '1', '--spp', str(per), '--set', f'firefly={a.firefly}',
                   '--set', f'integrator={a.integrator}', *gpu_extra, '--turntable', folder,
                   '--turntable-timeline', '--turntable-format', 'exr',
                   '--turntable-spp', str(frames * per)]
            code, out = run(cmd)
            frame = os.path.join(folder, f'{a.blur_frame + 1:05}.exr')
            if code == 0 and os.path.exists(frame):
                os.replace(frame, gpu)
            elif code == 0:
                code, out = 1, 'no frame ' + frame
        else:
            cmd = [a.exe, '--headless', *scene_args(name), *size, '--no-rr', '--raw',
                   '--scale', '1', '--spp', str(per), '--samples', str(frames * per),
                   '--frames', str(frames), '--set', f'firefly={a.firefly}',
                   '--set', f'integrator={a.integrator}', *gpu_extra, '--capture', gpu]
            code, out = run(cmd)
        with open(gpu + '.log', 'w', encoding='utf-8') as f:
            f.write(f'{cmd}\nexe sha256 {exe_hash}, exit {code}\n{out}')
        try:
            if code != 0:
                raise Rejected(failure(out))
            check(out, a.backend)
        except Rejected as e:
            print(f'{name:28} GPU FAILED  {str(e)[:300]}')
            failed += 1
            continue
        # The GPU's capture clamps each pixel's mean at 0 (post.hlsl `beauty`); a spectral mean
        # can be negative (hero wavelengths outside the gamut), so the CPU's is clamped the same
        # way to compare like with like. RGB means are never negative.
        # Checked before the clamp, which would turn -inf into 0.
        c = exr.read(cpu)
        if why := bad_pixel('CPU', c):
            print(f'{name:28} FAIL  {why}')
            failed += 1
            continue
        c = np.maximum(c, 0)
        ratio, z, (bz, br, at), why = test(exr.read(gpu), c, 8, a.z, a.floor)
        failed += bool(why)
        print(f'{name:28} {ratio:8.4f} {z:7.2f}  {br:.4f} {bz:6.2f} {at}  {"FAIL " + why if why else "ok"}{dropped}')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
