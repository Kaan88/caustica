"""Launches the exe for the measuring tools and checks what it says it did, so that no image or
timing is filed under a renderer or an upscaler that did not make it.

RENDER_OK names three things (src/main.rs): `backend=` displayed the picture, `tracer=` made it
(`cpu` in the software view, which a device that can't ray trace or CAUSTICA_NO_RT=1 falls back
to), and `upscaler=` brought it to the output size (`bicubic` when the one asked for can't run).

Used by oracle.py, backend_compare.py, upscale_quality.py, motion_error.py, native_aa.py,
integrator_sweep.py, rr_stability.py and perf_history.py; tested by test_compare.py.
"""
import functools
import hashlib
import json
import os
import re
import signal
import subprocess
import tempfile

# What a CPU-traced run prints besides `tracer=cpu` (builds before 2026-12-30 print only these).
CPU_MARKS = ('CPU_VIEW ', 'renders on the CPU (software)')
TIMEOUT = 900  # seconds; the longest run of these tools takes a few minutes


class Rejected(Exception):
    """A run whose image and timings must not be used."""


class FellBack(Rejected):
    """A good run in which another upscaler stood in for the one asked for."""


def kill_group(proc):
    """Linux: ends what is left of the process group `proc` led, if anything."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def kill_tree(proc):
    """Kills `proc` and every process it started (its own process group on Linux), and waits for
    its end."""
    try:
        if os.name == 'nt':
            # No console of its own, so a second Ctrl+C can't end taskkill first.
            subprocess.run(['taskkill', '/T', '/F', '/PID', str(proc.pid)], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            kill_group(proc)
    finally:
        proc.kill()  # nothing when it has ended
        proc.wait(timeout=30)


def run(cmd, timeout=TIMEOUT, cwd=None):
    """Runs `cmd` to its end: (exit code, stdout then stderr). After `timeout` seconds its process
    tree is killed; the code is then -1 and the output so far ends with a line that says so. On
    Linux children it leaves behind end with it (on Windows the app sees to that itself)."""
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
            code, note = -1, f'timed out after {timeout:g} s'
        except BaseException:  # Ctrl+C must not leave the app running
            kill_tree(proc)
            raise
        finally:
            if os.name != 'nt':
                kill_group(proc)
        text = ''
        for f in (out, err):
            f.seek(0)
            part = f.read().decode('utf-8', 'replace').replace('\r\n', '\n')
            # A stream cut off mid-line must not run into the next one.
            text += part if part.endswith('\n') or not part else part + '\n'
    return code, text + note


def failure(out):
    """The line that says why a run failed: its panic if it has one, else its last line. Rust puts
    the panic's message on the line after its place, so both are given. After a timeout, that and
    how far it got."""
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    late = lines.pop() if lines and lines[-1].startswith('timed out after ') else ''
    reason = lines[-1] if lines else '(no output)'
    for i, line in enumerate(lines):
        if 'panicked at' in line:
            message = [m for m in lines[i + 1:i + 2] if not m.startswith('note:')]
            reason = ' '.join([line, *message])
            break
    return f'{late}; before that: {reason}' if late else reason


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


def measured(cmd, backend=None, cwd=None, timeout=TIMEOUT):
    """Runs `cmd` and returns its checked RENDER_OK fields; Rejected also when it failed."""
    code, out = run(cmd, timeout, cwd)
    if code != 0:
        raise Rejected(f'exit {code}: {failure(out)}\n--- output\n{out}')
    return check(out, backend)


def sha256(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


@functools.lru_cache
def exe_hash(path, _changed):
    return sha256(path)


def remove(*paths):
    for path in paths:
        if os.path.exists(path):
            os.remove(path)


def clear_frames(folder, ext):
    """Makes `folder` and removes the numbered frames (00001.png, ...) an earlier export left there: a
    shorter one would leave its last ones standing."""
    os.makedirs(folder, exist_ok=True)
    for name in os.listdir(folder):
        if re.fullmatch(r'\d{5}\.' + ext, name):
            os.remove(os.path.join(folder, name))


def capture(cmd, path, backend=None, cwd=None, upscaler=None, timeout=TIMEOUT, made=None, log=None):
    """Runs `cmd` with `--capture` and files the image as `path`, but only once the run is accepted
    (with `upscaler`, only if RENDER_OK names that one, else FellBack). `made`: the file `cmd` writes by
    itself (a frame of an export), instead of `--capture`. Beside the image go which renderer made
    it (`<path>.run.json`) and the command, exe hash and output (`log`, by default `<path>.log`).
    A refused run leaves the image and the log of an earlier one alone: its output goes to
    `....rejected.log`. Returns the RENDER_OK fields."""
    path = os.path.abspath(path)
    log = log or path + '.log'
    rejected = os.path.splitext(log)[0] + '.rejected.log'
    stem, ext = os.path.splitext(path)
    part = made or f'{stem}.part{ext}'
    # What an earlier run left must not stand in for an image this one fails to write.
    remove(part, rejected)
    if not made:
        cmd = [*cmd, '--capture', part]
    cmd = [str(c) for c in cmd]
    code, out = run(cmd, timeout, cwd)
    stamp = exe_hash(cmd[0], os.stat(cmd[0]).st_mtime_ns) if os.path.isfile(cmd[0]) else 'unknown'
    text = f'{cmd}\nexe sha256 {stamp}, exit {code}\n{out}'
    try:
        if code != 0:
            raise Rejected(f'exit {code}: {failure(out)}')
        fields = check(out, backend)
        if upscaler:
            ran = fields.get('upscaler')
            if ran is None:
                raise Rejected('this exe does not report upscaler= on RENDER_OK (a build before 2026-12-30), '
                               'so a fallback to bicubic could not be told apart')
            if ran != upscaler:
                raise FellBack(f'asked for {upscaler}, {fields.get("backend")} ran {ran}')
        if not os.path.isfile(part):
            raise Rejected(f'RENDER_OK, but it wrote no {part}')
    except Rejected:
        with open(rejected, 'w', encoding='utf-8') as f:
            f.write(text)
        remove(part)
        raise
    remove(path + '.run.json')  # it speaks for the image replaced now
    os.replace(part, path)
    with open(path + '.run.json', 'w', encoding='utf-8') as f:
        json.dump({k: fields.get(k) for k in ('backend', 'tracer', 'upscaler', 'rr', 'samples', 'size')}, f)
    with open(log, 'w', encoding='utf-8') as f:
        f.write(text)
    return fields


def same_renderer(path, fields):
    """Refuses a cached image unless its record says the renderer of this run made it. One without a
    record (made before 2026-12-30) could be anyone's, the CPU's too."""
    try:
        with open(str(path) + '.run.json', encoding='utf-8') as f:
            made = json.load(f)['backend']
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit(f'nothing says which renderer made {path} (no {os.path.basename(str(path))}.run.json): '
                         'give another --out, or move it away to render it again') from None
    if made != fields.get('backend'):
        raise SystemExit(f'{path} was rendered by {made}, this run by {fields.get("backend")}: give another --out')
