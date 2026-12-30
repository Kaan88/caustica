"""Tests of what decides a comparison: oracle.py's test and CPU reuse, and what caustica_run.py,
the tools that use it and run_check.ps1 accept from a run. No GPU, no exe and no scene files; a
few seconds. Tests of tools that need Pillow, or a PowerShell, are skipped where there is none.

    python tools/test_compare.py
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backend_compare  # noqa: E402
import caustica_run  # noqa: E402
import exr  # noqa: E402
import integrator_sweep  # noqa: E402
import oracle  # noqa: E402

Z, FLOOR = 4.0, 0.002  # both tools' defaults


def flat(size=64):
    return np.ones((size, size, 3), np.float32)


def score(g, c):
    """The verdict on `g` against `c`, with numpy's warnings as errors: nothing may reach the
    statistics that has no value."""
    with np.errstate(all='raise', under='ignore'):
        return oracle.test(g, c, 8, Z, FLOOR)


def reasons(g, c):
    """Why `g` fails against `c`, and `c` against `g`."""
    return score(g, c)[3], score(c, g)[3]


class Verdict(unittest.TestCase):
    def test_equal_images_pass(self):
        ratio, z, _, why = score(flat(), flat())
        self.assertEqual((ratio, z, why), (1, 0, ''))

    def test_one_nan_pixel_fails(self):
        """The review's first example: it used to give ratio nan, z nan and a pass."""
        g = flat()
        g[10, 20, 1] = np.nan
        why = score(g, flat())[3]
        self.assertIn('GPU image', why)
        self.assertIn('x 20, y 10', why)

    def test_the_reference_is_checked_too(self):
        for value in (np.nan, np.inf, -np.inf):
            c = flat()
            c[3, 5] = value
            why = score(flat(), c)[3]
            self.assertIn('CPU image', why)
            self.assertIn('x 5, y 3', why)

    def test_the_first_bad_pixel_is_named_in_reading_order(self):
        g = flat()
        g[9, 1] = g[2, 60] = np.inf
        self.assertIn('2 pixel(s) not finite, the first at x 60, y 2', score(g, flat())[3])

    def test_a_small_offset_does_not_hide_an_eight_percent_block(self):
        """The review's second example: one 8 x 8 pixel block 0.1 % brighter throughout (a huge z),
        another whose rows are 4 % and 12 % brighter (8 % at 16 standard errors)."""
        g = flat()
        g[0:8, 0:8] *= 1.001
        g[16:24, 32:40][0::2] *= 1.04
        g[16:24, 32:40][1::2] *= 1.12
        ratio, _, (z, block, at), why = score(g, flat())
        self.assertLess(abs(ratio - 1), FLOOR)  # the whole image alone would pass
        self.assertEqual(at, (2, 4))
        self.assertAlmostEqual(block, 1.08, 4)
        self.assertAlmostEqual(z, 16, 1)
        self.assertEqual(why, '1 block(s) off')

    def test_a_pass_shows_the_block_with_the_largest_z(self):
        g = flat()
        g[0:8, 0:8] *= 1.001
        _, _, (_, block, at), why = score(g, flat())
        self.assertEqual((at, why), ((0, 0), ''))
        self.assertAlmostEqual(block, 1.001, 4)

    def test_noise_passes_and_a_bias_fails(self):
        rng = np.random.default_rng(1)
        g, c = (flat(256) + rng.normal(0, 0.2, (256, 256, 1)).astype(np.float32) for _ in range(2))
        self.assertEqual(score(g, c)[3], '')
        self.assertIn('mean off +1.', score(g * 1.015, c)[3])

    def test_a_block_lit_in_one_image_only_fails(self):
        """The dark-block skip looked at the reference alone, so this passed one way round."""
        c = flat()
        c[16:24, 32:40] = 0
        g = c.copy()
        g[16:24, 32:40] = 0.1
        for why in reasons(g, c):
            self.assertEqual(why, '1 block(s) off')

    def test_a_block_dark_in_both_is_left_out(self):
        g, c = flat(), flat()
        g[16:24, 32:40], c[16:24, 32:40] = 2e-5, 6e-5  # three times off, under 1e-4 of the mean
        self.assertEqual(reasons(g, c), ('', ''))

    def test_an_all_black_image_fails(self):
        """Black against anything skipped every block; ten lit pixels are too few for the mean's z."""
        black, sparse = flat() * 0, flat() * 0
        sparse[3, ::7] = 50
        self.assertEqual(reasons(black, black)[0], 'GPU and CPU image: all black')
        self.assertEqual(reasons(sparse, black), ('CPU image: all black', 'GPU image: all black'))
        self.assertEqual(reasons(sparse, sparse), ('', ''))

    def test_shared_bright_pixels_do_not_hide_the_rest(self):
        """Ten huge pixels in both images made every ordinary block dark by comparison, and at 1e38
        overflowed the mean, so that every difference was 0 of it."""
        for value in (1e10, 1e38):
            c = flat()
            c[::6, 5][:10] = value
            g = c.copy()
            g[32:] *= np.where(g[32:] > 1, 1, np.float32(1.5))
            for why in reasons(g, c):
                self.assertIn('block(s) off', why)
            self.assertEqual(reasons(c, c.copy()), ('', ''))

    def test_compressed_luminance_sees_past_many_shared_bright_pixels(self):
        """What the plain test can't: 300 shared pixels of 1e6 lift every block's mean so far that a half
        lit 1.5 times is under all relative limits."""
        g, c = flat(256), flat(256)
        g[128:] *= 1.5
        at = np.random.default_rng(3).choice(256 * 256, 300, replace=False)
        for image in (g, c):
            image.reshape(-1, 3)[at] = 1e6
        self.assertEqual(reasons(g, c), ('', ''))
        small = [(x / (1 + x)) for x in (g, c)]  # grey images: the same as l/(1+l)
        self.assertTrue(all('32 block(s) off' in why for why in reasons(*small)))

    def test_the_block_limits_are_z_5_and_2_percent(self):
        """Just inside and just outside each one; a block has to break both."""
        def block(offset, z):
            g, spread = flat(), 8 * offset / z  # 64 pixels: 8 standard errors to a deviation
            g[8:16, 8:16][0::2] += offset + spread
            g[8:16, 8:16][1::2] += offset - spread
            return score(g, flat())[3]
        for sign in (1, -1):
            self.assertEqual(block(sign * 0.03, 4.9), '')
            self.assertEqual(block(sign * 0.03, 5.1), '1 block(s) off')
            self.assertEqual(block(sign * 0.0195, 20), '')
            self.assertEqual(block(sign * 0.0205, 20), '1 block(s) off')

    def test_a_pixel_too_bright_to_judge_fails(self):
        """One such pixel is a single standard error, whatever its size."""
        g = flat()
        g[7, 9] = 1e30
        for why in reasons(g, flat()):
            self.assertIn('at x 9, y 7: too bright', why)

    def test_only_rgb_images_are_compared(self):
        rgba = np.ones((64, 64, 4), np.float32)
        self.assertIn('not RGB images', score(rgba, rgba)[3])
        self.assertIn('not RGB images', score(rgba[..., 0], rgba[..., 0])[3])

    def test_sizes_must_match(self):
        self.assertIn('sizes differ', score(flat(64), flat(32))[3])


def log(backend='vulkan', extra='', before=''):
    return (f'{before}RENDER_OK frames=256 samples=1024 gpu_ms=1.500 rr=false size=960x600 gpu_ms_mean=1.400 '
            f'frame_ms_mean=1.600 fence_wait_ms_mean=0.000 trace_ms_mean=1.300 reconstruct_ms_mean=0.000 '
            f'display_ms_mean=0.080 ui_ms_mean=0.010 backend={backend} {extra}meter_ev=none exposure=1.0e0\n')


CPU_TRACED = (
    log(before='CPU_VIEW samples=1024 seconds=3.0 threads=32 images=9 missing=[]\n'),
    log() + 'CAUSTICA_NO_RT=1 forces the display-only path: the view renders on the CPU (software)\n',
    log(extra='tracer=cpu upscaler=none '),
)
GPU_TRACED = log(extra='tracer=gpu upscaler=none ')
REFERENCE = 'REFERENCE_OK spp=512 size=320x240 seconds=1.0 dropped=0\n'


def exe(gpu=GPU_TRACED, code=0, writes=True, cpu=(0, REFERENCE), calls=None):
    """A stand-in for caustica_run.run: a `--reference` run ends as `cpu` says, any other prints
    `gpu` and exits `code`; a good one writes its capture unless `writes` is off."""
    def run(cmd, timeout=None, cwd=None):
        cmd = [str(c) for c in cmd]
        if calls is not None:
            calls.append((cmd, timeout))
        result = cpu if '--reference' in cmd else (code, gpu)
        if writes and '--capture' in cmd:
            with open(cmd[cmd.index('--capture') + 1], 'wb') as f:
                f.write(b'new')
        return result
    return mock.patch.object(caustica_run, 'run', run)


def call(main, *argv):
    """(exit code, what it printed) of a tool's main()."""
    out = io.StringIO()
    with mock.patch.object(sys, 'argv', ['x', *argv]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            main()
        except SystemExit as e:
            return (e.code if isinstance(e.code, int) else 1 if e.code else 0), out.getvalue() + str(e.code)
    return 0, out.getvalue()


def images(**by_name):
    """exr.read by a part of the file's name; plain ones for the rest."""
    return mock.patch.object(exr, 'read', lambda path: next((v for k, v in by_name.items() if f'.{k}' in str(path)), flat()).copy())


class Runs(unittest.TestCase):
    def test_a_gpu_run_is_taken(self):
        t = backend_compare.timings(caustica_run.check(log(extra='tracer=gpu upscaler=none '), 'vulkan'))
        self.assertEqual((t['gpu_ms_mean'], t['trace_ms_mean']), (1.4, 1.3))

    def refused(self, out, why, backend='vulkan'):
        with self.assertRaisesRegex(caustica_run.Rejected, why):
            caustica_run.check(out, backend)

    def test_a_cpu_traced_run_is_rejected(self):
        """The review's third finding, and the two other ways such a run shows."""
        for out in CPU_TRACED:
            for backend in ('vulkan', None):  # the oracle's GPU side may name no renderer
                self.refused(out, 'the CPU traced this run', backend)

    def test_the_wrong_renderer_is_rejected(self):
        self.refused(log(), 'asked for d3d12, RENDER_OK says vulkan', 'd3d12')

    def test_no_render_ok_is_rejected(self):
        self.refused('STARTUP\nERROR: x\n', 'no RENDER_OK: ERROR: x')

    def test_an_upscaler_that_did_not_run_leaves_no_image_under_its_name(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'fsr.exr')

            def fake(cmd, *_):
                open(cmd[cmd.index('--capture') + 1], 'w').close()
                return 0, log(extra=f'tracer=gpu upscaler={ran} ')
            with mock.patch.object(caustica_run, 'run', fake):
                ran = 'bicubic'
                with self.assertRaisesRegex(caustica_run.FellBack, 'asked for fsr, vulkan ran bicubic'):
                    caustica_run.capture(['exe'], path, upscaler='fsr')
                self.assertFalse(os.path.exists(path))
                ran = 'fsr'
                fields = caustica_run.capture(['exe'], path, upscaler='fsr')
                self.assertTrue(os.path.exists(path))
            caustica_run.same_renderer(path, fields)
            with self.assertRaises(SystemExit):
                caustica_run.same_renderer(path, {'backend': 'd3d12'})

    def test_a_panic_shows_its_message(self):
        out = ("STARTUP gpu 900\nthread 'main' (42) panicked at src/vulkan.rs:9:5:\nout of device memory\n"
               'note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace\n')
        self.assertEqual(caustica_run.failure(out), "thread 'main' (42) panicked at src/vulkan.rs:9:5: out of device memory")
        self.assertEqual(caustica_run.failure('a\nlast\n\n'), 'last')
        late = 'timed out after 900 s'
        self.assertEqual(caustica_run.failure(f'STARTUP pipelines 1381\n{late}'), f'{late}; before that: STARTUP pipelines 1381')
        self.assertIn('out of device memory', caustica_run.failure(out + late))

    def test_a_timeout_ends_the_children_and_keeps_the_output(self):
        with tempfile.TemporaryDirectory() as folder:
            alive = os.path.join(folder, 'alive')
            child = f'import time\nfor _ in range(200):\n open({alive!r}, "a").write("x")\n time.sleep(0.05)'
            parent = f'import subprocess, sys\nprint("started", flush=True)\nsubprocess.run([sys.executable, "-c", {child!r}])'
            begun = time.monotonic()
            code, out = caustica_run.run([sys.executable, '-c', parent], timeout=2)
            self.assertLess(time.monotonic() - begun, 9)
            self.assertEqual(code, -1)
            self.assertIn('started', out)
            self.assertIn('timed out after 2 s', out)
            self.assertTrue(os.path.exists(alive), 'the child never ran')
            size = os.path.getsize(alive)
            time.sleep(0.5)
            self.assertEqual(os.path.getsize(alive), size, 'the child outlived the timeout')


    def test_stdout_cut_off_mid_line_does_not_run_into_stderr(self):
        code, out = caustica_run.run([sys.executable, '-c', 'import sys; sys.stdout.write("half"); sys.stderr.write("ERROR: x")'])
        self.assertEqual((code, out), (0, 'half\nERROR: x\n'))

    @unittest.skipIf(os.name == 'nt', 'Windows: the app ends its own children (src/platform.rs)')
    def test_children_do_not_outlive_a_run_that_ended(self):
        child = 'import time; time.sleep(60)'
        parent = f'import subprocess, sys\nprint(subprocess.Popen([sys.executable, "-c", {child!r}]).pid)'
        pid = int(caustica_run.run([sys.executable, '-c', parent])[1])
        for _ in range(50):  # killed at once, reaped by init a moment later
            if not os.path.exists(f'/proc/{pid}'):
                return
            time.sleep(0.1)
        self.assertIn(' Z ', open(f'/proc/{pid}/stat').read())


class Files(unittest.TestCase):
    """No image an earlier run left may be taken for this one's."""
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def file(self, name, text='old'):
        path = os.path.join(self.folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
        return path

    def read(self, name):
        with open(os.path.join(self.folder, name), encoding='utf-8') as f:
            return f.read()

    def test_a_run_that_wrote_no_image_is_refused(self):
        self.file('a.part.exr')
        path = self.file('a.exr')
        with exe(writes=False), self.assertRaisesRegex(caustica_run.Rejected, 'wrote no'):
            caustica_run.capture(['x'], path)

    def test_a_refused_run_leaves_the_earlier_image_and_log_alone(self):
        path = os.path.join(self.folder, 'a.exr')
        with exe():
            caustica_run.capture(['x'], path, 'vulkan')
        self.file('a.exr', 'accepted')
        with exe(CPU_TRACED[2]), self.assertRaises(caustica_run.Rejected):
            caustica_run.capture(['x'], path, 'vulkan')
        self.assertEqual(self.read('a.exr'), 'accepted')
        self.assertIn('tracer=gpu', self.read('a.exr.log'))
        self.assertIn('tracer=cpu', self.read('a.exr.rejected.log'))
        self.assertFalse(os.path.exists(os.path.join(self.folder, 'a.part.exr')))

    def test_a_cached_image_without_a_record_is_refused(self):
        path = self.file('ref.exr')
        for record in (None, 'not json', '{}'):
            if record is not None:
                self.file('ref.exr.run.json', record)
            with self.assertRaisesRegex(SystemExit, 'nothing says which renderer made'):
                caustica_run.same_renderer(path, {'backend': 'vulkan'})

    def oracle(self, *argv):
        return call(oracle.main, '--exe', sys.executable, '--scenes', 'preset:0', '--out', self.folder, *argv)

    def test_the_oracle_takes_no_left_over_frame(self):
        """A timeline that got shorter leaves the last frames of the longer one."""
        self.file('preset-0-frames/00003.exr')
        with exe(), images():
            code, out = self.oracle('--blur-frame', '2')
        self.assertIn('wrote no', out)
        self.assertEqual(code, 1)

    def test_the_oracle_checks_the_reference_before_it_clamps_it(self):
        """The clamp at 0 would turn -inf into an ordinary black pixel."""
        c = flat()
        c[3, 5] = -np.inf
        with exe(), images(cpu0=c):
            code, out = self.oracle()
        self.assertIn('FAIL  CPU image: 1 pixel(s) not finite, the first at x 5, y 3', out)
        self.assertEqual(code, 1)
        with exe(), images():
            self.assertEqual(self.oracle()[0], 0)

    def test_the_oracle_refuses_runs_that_did_not_do_the_work(self):
        for stand_in, says in ((exe(CPU_TRACED[2]), 'GPU FAILED  the CPU traced this run'),
                               (exe(code=3), 'GPU FAILED  exit 3'),
                               (exe(cpu=(-1, 'timed out after 9 s')), 'CPU FAILED  exit -1'),
                               (exe(cpu=(0, '')), 'CPU FAILED')):
            with stand_in, images():
                code, out = self.oracle()
            self.assertIn(says, out)
            self.assertEqual(code, 1, says)

    def test_the_oracle_skips_only_what_the_reference_refuses(self):
        """The app exits with 1 for a mistyped scene as for one the reference has no model for; both
        used to be a SKIP, and the run a pass."""
        for error in ('No scene file or scene named sponza-clth', 'Unknown setting exact_glas',
                      'STARTUP x\nCould not write a.part.exr: disk full'):
            with exe(cpu=(1, error + '\n')), images():
                code, out = self.oracle()
            self.assertIn('CPU FAILED  exit 1: ' + error.splitlines()[-1], out)
            self.assertEqual(code, 1, error)
        source = ''
        for name in ('progressive.rs', 'prepare.rs'):
            with open(os.path.join(oracle.ROOT, 'src', 'reference', name), encoding='utf-8') as f:
                source += f.read()
        for words in oracle.REFUSALS:
            self.assertIn('"' + words, source, 'the app says it in other words')
            with exe(cpu=(1, f'STARTUP x\n{words} fur\n')), images():
                self.assertEqual((self.oracle()[0], self.oracle('--strict')[0]), (0, 1))

    def test_a_scene_name_is_never_a_folder(self):
        """A path to no file, and a title with a slash, used to name a file in a folder that is not
        there, which ended the whole run."""
        for name, stem in (('scenes/builtin/typo.json', 'typo'), ('A/B', 'A-B'), ('C\\D: 1?', 'C-D- 1-'), ('preset:0', 'preset-0')):
            self.assertEqual(oracle.stem_of(name), stem)
        names = 'scenes/builtin/typo.json,A/B,preset:0'
        with exe(code=1), images():
            code, out = call(oracle.main, '--exe', sys.executable, '--scenes', names, '--out', self.folder)
        self.assertEqual((code, out.count('GPU FAILED')), (1, 3), out)
        with exe(), images():
            code, out = call(backend_compare.main, '--exe', sys.executable, '--scenes', names, '--out', self.folder)
        self.assertEqual((code, out.count('asked for d3d12')), (1, 3), out)

    def test_a_failed_rr_run_fails_its_scene(self):
        """backend_compare.py --rr printed the error, called the scene ok and exited 0."""
        real = caustica_run.capture

        def capture(cmd, path, backend, **more):
            if '--require-rr' in cmd:
                raise caustica_run.Rejected('exit 1: DLSS RR unavailable')
            return real(cmd, path, None, **more)
        with exe(), images(), mock.patch.object(caustica_run, 'capture', capture):
            for more, code in (((), 0), (('--rr',), 1)):
                got, out = call(backend_compare.main, '--exe', sys.executable, '--scenes', 'preset:0', '--out', self.folder, *more)
                self.assertEqual(got, code, out)
                self.assertEqual('FAILED the RR run on d3d12 and vulkan' in out, bool(code))

    def test_every_run_has_a_time_limit(self):
        calls = []
        with exe(calls=calls), images():
            self.oracle()
            caustica_run.measured(['x'])
            caustica_run.capture(['x'], os.path.join(self.folder, 'b.exr'))
        self.assertEqual(len(calls), 4)
        import inspect
        self.assertEqual(inspect.signature(caustica_run.run).parameters['timeout'].default, caustica_run.TIMEOUT)
        self.assertTrue(all(limit for _, limit in calls), calls)

    def test_the_sweep_refuses_a_cpu_traced_run(self):
        """It took any RENDER_OK, and its exit code was always 0."""
        with images(), mock.patch.object(integrator_sweep.glob, 'glob', lambda _: ['scenes/builtin/a.json']):
            for out, code in ((GPU_TRACED, 0), (CPU_TRACED[2], 1)):
                with exe(out):
                    self.assertEqual(call(integrator_sweep.main, 'x', self.folder)[0], code)

    def test_native_aa_refuses_a_cpu_traced_run_and_an_unrecorded_reference(self):
        try:
            import native_aa
        except ImportError as e:
            self.skipTest(str(e))
        argv = ('--exe', 'x', '--tag', 't', '--out', self.folder)
        big = np.random.default_rng(1).random((480, 640, 3), np.float32) + 0.5
        with mock.patch.object(exr, 'read', lambda _: big):
            with exe(CPU_TRACED[2]), self.assertRaises(caustica_run.Rejected):
                call(native_aa.main, *argv)
            with exe():
                self.assertEqual(call(native_aa.main, *argv)[0], 0)
                os.remove(os.path.join(self.folder, 'ref_edges_still_box1.exr.run.json'))
                self.assertIn('nothing says which renderer', call(native_aa.main, *argv)[1])

    def test_rr_stability_scores_only_its_own_frames(self):
        try:
            import rr_stability
        except ImportError as e:
            self.skipTest(str(e))
        for i in range(32):
            self.file(f'stationary/{i + 65:05}.png')
        self.file('stationary.run.json', '{"backend": "vulkan"}')
        with exe(code=1), self.assertRaises(caustica_run.Rejected):
            call(rr_stability.main, '--exe', 'x', '--output', self.folder)
        self.assertFalse(os.path.exists(os.path.join(self.folder, 'stationary.run.json')), 'it speaks for frames that are gone')
        with exe(), self.assertRaisesRegex(AssertionError, 'Expected 32 frames in .*, got 0'):
            call(rr_stability.main, '--exe', 'x', '--output', self.folder)

    def test_the_powershell_tools_check_the_same(self):
        shell = shutil.which('pwsh') or shutil.which('powershell')
        if not shell:
            self.skipTest('no PowerShell')
        cases = [(0, GPU_TRACED, 'vulkan', ''), (0, CPU_TRACED[0], 'vulkan', 'the CPU traced it'),
                 (0, CPU_TRACED[1], '', 'the CPU traced it'), (0, CPU_TRACED[2], '', 'the CPU traced it'),
                 (3, GPU_TRACED, 'vulkan', 'exit code 3'), (0, 'x', '', 'no RENDER_OK'),
                 (0, GPU_TRACED, 'd3d12', "it ran on 'vulkan', not d3d12")]
        script = ". '" + os.path.join(oracle.ROOT, 'tools', 'run_check.ps1') + "'\n"
        empty = self.file('empty', '')
        for i, (code, out, backend, _) in enumerate(cases):
            text = self.file(f'{i}.txt', out)
            # The old marks are on stderr as often as on stdout.
            a, b = (text, empty) if i % 2 else (empty, text)
            script += f"'[' + (Get-RunProblem {code} '{a}' '{b}' '{backend}') + ']'\n"
        done = subprocess.run([shell, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', self.file('check.ps1', script)],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.stdout.split('\n')[:-1], [f'[{why}]' for *_, why in cases], done.stderr)


class Reuse(unittest.TestCase):
    def test_only_an_exact_match_is_reused(self):
        with tempfile.TemporaryDirectory() as folder:
            capture = os.path.join(folder, 'preset-0.cpu0.exr')
            with open(capture, 'wb') as f:
                f.write(b'image')
            made = oracle.made_from('exe1', 'preset:0', None, ['--width', '320', '--set', 'integrator=0'])
            self.assertFalse(oracle.reusable(capture, made), 'no sidecar')
            with open(capture + '.args.json', 'w', encoding='utf-8') as f:
                json.dump({**made, 'capture_sha256': oracle.sha256(capture)}, f)
            self.assertTrue(oracle.reusable(capture, made))
            for other in ({'exe_sha256': 'exe2'}, {'scene_sha256': 'edited'}, {'args': ['--width', '640']},
                          {'env': {'CAUSTICA_X': '1'}}):
                self.assertFalse(oracle.reusable(capture, {**made, **other}), other)
            with open(capture, 'ab') as f:
                f.write(b'!')
            self.assertFalse(oracle.reusable(capture, made), 'the image changed since')

    def test_a_scene_whose_file_is_not_found_is_never_reused(self):
        made = oracle.made_from('exe1', 'No such scene', oracle.scene_file('No such scene'), [])
        self.assertIsNone(made['scene_sha256'])
        self.assertFalse(oracle.reusable('missing.exr', made))

    def test_other_json_files_do_not_stop_the_search(self):
        """A list, a title that is no text, a pack that lists another folder's file."""
        with tempfile.TemporaryDirectory() as root:
            for path, content in (('builtin/list.json', [1]), ('builtin/number.json', {'title': 7}), ('user/lamp.json', {'title': 'Lamp'}),
                                  ('list/pack.json', [1]), ('list/a.json', {}), ('odd/pack.json', {'scenes': ['../user/lamp.json', 3]}),
                                  ('odd/b.json', {})):
                os.makedirs(os.path.join(root, 'scenes', os.path.dirname(path)), exist_ok=True)
                with open(os.path.join(root, 'scenes', path), 'w', encoding='utf-8') as f:
                    json.dump(content, f)
            with mock.patch.object(oracle, 'ROOT', root):
                for name, pack in (('lamp', 'user'), ('number', 'builtin'), ('a', 'list'), ('b', 'odd')):
                    self.assertEqual(os.path.basename(os.path.dirname(oracle.scene_file(name) or '')), pack, name)
                self.assertIsNone(oracle.scene_file('preset:0'))

    def test_the_file_hashed_is_the_file_rendered(self):
        """Found as the app finds it (by title or file name, any case, built-in first, the user's last),
        and both sides are given its path."""
        with tempfile.TemporaryDirectory() as root:
            for path, title in (('user/lamp.json', 'x'), ('meshes/lamp.json', 'y'), ('builtin/old.json', 'Lamp'),
                                ('meshes/only.json', ''), ('meshes/pack.json', 'only'), ('models/readme.txt', '')):
                os.makedirs(os.path.join(root, 'scenes', os.path.dirname(path)), exist_ok=True)
                with open(os.path.join(root, 'scenes', path), 'w', encoding='utf-8') as f:
                    json.dump({'title': title}, f)

            def found(name):
                path = oracle.scene_file(name)
                return path and os.path.relpath(path, os.path.join(root, 'scenes')).replace(os.sep, '/')
            with mock.patch.object(oracle, 'ROOT', root):
                self.assertEqual([found(n) for n in ('lamp', 'X', 'ONLY', 'pack', 'nothing')],
                                 ['builtin/old.json', 'user/lamp.json', 'meshes/only.json', None, None])
                calls = []
                with exe(calls=calls), images():
                    call(oracle.main, '--exe', sys.executable, '--scenes', 'lamp', '--out', root)
            self.assertEqual([cmd[cmd.index('--scene') + 1] for cmd, _ in calls],
                             [os.path.join(root, 'scenes', 'builtin', 'old.json')] * 2)


class Pins(unittest.TestCase):
    def test_the_pin_is_named_and_can_be_left_out(self):
        """The switches each renderer gets for sponza-cloth, and the summary, with and without --no-pin."""
        for more, pinned in (((), True), (('--no-pin',), False)):
            calls = []
            # The stand-in is always Vulkan; only what is asked for and printed matters here.
            with tempfile.TemporaryDirectory() as folder, exe(calls=calls), images(), \
                    mock.patch.object(caustica_run, 'check', lambda *_: caustica_run.render_ok(GPU_TRACED)):
                code, out = call(backend_compare.main, '--exe', sys.executable, '--scenes', 'sponza-cloth,preset:0', '--out', folder, *more)
            self.assertEqual(code, 0, out)
            self.assertEqual([('lod0_textures=true' in cmd) for cmd, _ in calls], [pinned, pinned, False, False])
            self.assertEqual('PINNED, not compared as shipped' in out, pinned)
            self.assertEqual('sponza-cloth (--set lod0_textures=true)' in out, pinned)


if __name__ == '__main__':
    unittest.main()
