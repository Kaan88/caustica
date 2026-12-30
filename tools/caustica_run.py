"""Launches the exe for the measuring tools and checks what it says it did, so that no image or
timing is filed under a renderer or an upscaler that did not make it.

RENDER_OK names three things (src/main.rs): `backend=` displayed the picture, `tracer=` made it
(`cpu` in the software view, which a device that can't ray trace or CAUSTICA_NO_RT=1 falls back
to), and `upscaler=` brought it to the output size (`bicubic` when the one asked for can't run).

Used by oracle.py, backend_compare.py, upscale_quality.py, motion_error.py, rr_stability.py and
perf_history.py; tested by test_compare.py.
"""
import json
import os
import re
import signal
import subprocess
import tempfile

# What a CPU-traced run prints besides `tracer=cpu` (builds before 2026-12-30 print only these).
CPU_MARKS = ('CPU_VIEW ', 'renders on the CPU (software)')


class Rejected(Exception):
    """A run whose image and timings must not be used."""


class FellBack(Rejected):
    """A good run in which another upscaler stood in for the one asked for."""


def kill_tree(proc):
    """Kills `proc` and every process it started (its own process group on Linux)."""
    if os.name == 'nt':
        subprocess.run(['taskkill', '/T', '/F', '/PID', str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()


def run(cmd, timeout=None, cwd=None):
    """Runs `cmd` to its end: (exit code, stdout then stderr). After `timeout` seconds its process
    tree is killed; the code is then -1 and the output so far ends with a line that says so."""
    if os.name == 'nt':
        group = {'creationflags': subprocess.CREATE_NO_WINDOW}
    else:
        group = {'start_new_session': True}
    # Files, not pipes: a child that inherited a pipe would keep the read waiting after the app
    # itself has ended.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen([str(c) for c in cmd], stdin=subprocess.DEVNULL, stdout=out, stderr=err, cwd=cwd, **group)
        note = ''
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            code, note = -1, f'\ntimed out after {timeout:g} s'
        except BaseException:  # Ctrl+C must not leave the app running
            kill_tree(proc)
            raise
        text = ''
        for f in (out, err):
            f.seek(0)
            text += f.read().decode('utf-8', 'replace').replace('\r\n', '\n')
    return code, text + note


def failure(out):
    """The line that says why a run failed: its panic if it has one, else its last line. Rust puts
    the panic's message on the line after its place, so both are given."""
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    for i, line in enumerate(lines):
        if 'panicked at' in line:
            message = [m for m in lines[i + 1:i + 2] if not m.startswith('note:')]
            return ' '.join([line, *message])
    return lines[-1] if lines else '(no output)'


def render_ok(out):
    """The fields of the RENDER_OK line, as strings."""
    line = next((line for line in out.splitlines() if line.startswith('RENDER_OK')), None)
    if line is None:
        raise Rejected('no RENDER_OK: ' + failure(out)[:200])
    return dict(re.findall(r'(\w+)=(\S+)', line))


def check(out, backend=None):
    """The RENDER_OK fields of a run the GPU traced, on `backend` when one is given. Raises
    Rejected for any other run."""
    fields = render_ok(out)
    if fields.get('tracer') == 'cpu' or any(mark in out for mark in CPU_MARKS):
        raise Rejected('the CPU traced this run, not the GPU (no ray tracing on this device, CAUSTICA_NO_RT=1 or --cpu)')
    if backend and fields.get('backend') != backend:
        raise Rejected(f'asked for {backend}, RENDER_OK says {fields.get("backend", "nothing")}')
    return fields


def measured(cmd, backend=None, cwd=None, timeout=None):
    """Runs `cmd` and returns its checked RENDER_OK fields; Rejected also when it failed."""
    code, out = run(cmd, timeout, cwd)
    if code != 0:
        raise Rejected(f'exit {code}: {failure(out)}\n--- output\n{out}')
    return check(out, backend)


def capture(cmd, path, backend=None, cwd=None, upscaler=None):
    """Runs `cmd` with `--capture path`. The image only gets that name once the run is accepted
    (with `upscaler`, only if RENDER_OK names that one, else FellBack); which renderer made it goes beside it
    in `<path>.run.json`. Returns the RENDER_OK fields."""
    path = os.path.abspath(path)
    stem, ext = os.path.splitext(path)
    part = f'{stem}.part{ext}'
    fields = measured([*cmd, '--capture', part], backend, cwd)
    if upscaler:
        ran = fields.get('upscaler')
        if ran is None:
            raise SystemExit('this exe does not report upscaler= on RENDER_OK (a build before 2026-12-30), '
                             'so a fallback to bicubic could not be told apart')
        if ran != upscaler:
            raise FellBack(f'asked for {upscaler}, {fields.get("backend")} ran {ran}')
    os.replace(part, path)
    with open(path + '.run.json', 'w', encoding='utf-8') as f:
        json.dump({k: fields.get(k) for k in ('backend', 'tracer', 'upscaler', 'rr', 'samples', 'size')}, f)
    return fields


def same_renderer(path, fields):
    """A cached image is used only with runs of the renderer that made it. One without a record
    (made before 2026-12-30) is accepted with a note."""
    try:
        with open(str(path) + '.run.json', encoding='utf-8') as f:
            made = json.load(f)['backend']
    except (OSError, ValueError, KeyError):
        print(f'note: nothing says which renderer made {path}; delete it to render it again')
        return
    if made != fields.get('backend'):
        raise SystemExit(f'{path} was rendered by {made}, this run by {fields.get("backend")}: give another --out')
