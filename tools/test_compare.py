"""Tests of what decides a comparison: oracle.py's test and CPU reuse, and caustica_run.py's check of
what a run reports. No GPU, no exe and no scene files; a few seconds.

    python tools/test_compare.py
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backend_compare  # noqa: E402
import caustica_run  # noqa: E402
import oracle  # noqa: E402

Z, FLOOR = 4.0, 0.002  # both tools' defaults


def flat(size=64):
    return np.ones((size, size, 3), np.float32)


def score(g, c):
    """The verdict on `g` against `c`, with numpy's warnings as errors: nothing may reach the
    statistics that has no value."""
    with np.errstate(all='raise', under='ignore'):
        return oracle.test(g, c, 8, Z, FLOOR)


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

    def test_pixels_whose_squares_overflow_fail(self):
        g = flat()
        g[0, 0] = 1e30
        with np.errstate(over='ignore'):
            self.assertIn('overflow', oracle.test(g, flat(), 8, Z, FLOOR)[3])

    def test_sizes_must_match(self):
        self.assertIn('sizes differ', score(flat(64), flat(32))[3])


def log(backend='vulkan', extra='', before=''):
    return (f'{before}RENDER_OK frames=256 samples=1024 gpu_ms=1.500 rr=false size=960x600 gpu_ms_mean=1.400 '
            f'frame_ms_mean=1.600 fence_wait_ms_mean=0.000 trace_ms_mean=1.300 reconstruct_ms_mean=0.000 '
            f'display_ms_mean=0.080 ui_ms_mean=0.010 backend={backend} {extra}meter_ev=none exposure=1.0e0\n')


class Runs(unittest.TestCase):
    def test_a_gpu_run_is_taken(self):
        t, why = backend_compare.timings(log(extra='tracer=gpu upscaler=none '), 'vulkan')
        self.assertEqual((t['gpu_ms_mean'], t['trace_ms_mean'], why), (1.4, 1.3, ''))

    def test_a_cpu_traced_run_is_rejected(self):
        """The review's third finding, and the two other ways such a run shows."""
        cpu_view = 'CPU_VIEW samples=1024 seconds=3.0 threads=32 images=9 missing=[]\n'
        no_rt = 'CAUSTICA_NO_RT=1 forces the display-only path: the view renders on the CPU (software)\n'
        for out in (log(before=cpu_view), log() + no_rt, log(extra='tracer=cpu upscaler=none ')):
            t, why = backend_compare.timings(out, 'vulkan')
            self.assertIsNone(t)
            self.assertIn('the CPU traced this run', why)
            # The oracle's GPU side, which may name no renderer.
            with self.assertRaises(caustica_run.Rejected):
                caustica_run.check(out)

    def test_the_wrong_renderer_is_rejected(self):
        self.assertIn('asked for d3d12, RENDER_OK says vulkan', backend_compare.timings(log(), 'd3d12')[1])

    def test_no_render_ok_is_rejected(self):
        self.assertIn('no RENDER_OK: ERROR: x', backend_compare.timings('STARTUP\nERROR: x\n', 'vulkan')[1])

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


class Reuse(unittest.TestCase):
    def test_only_an_exact_match_is_reused(self):
        with tempfile.TemporaryDirectory() as folder:
            capture = os.path.join(folder, 'preset-0.cpu0.exr')
            with open(capture, 'wb') as f:
                f.write(b'image')
            made = oracle.made_from('exe1', 'preset:0', ['--width', '320', '--set', 'integrator=0'])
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
        made = oracle.made_from('exe1', 'No such scene, by title', [])
        self.assertIsNone(made['scene_sha256'])
        self.assertFalse(oracle.reusable('missing.exr', made))


class Pins(unittest.TestCase):
    def test_no_pin_leaves_the_pins_out(self):
        """The switches each renderer gets for sponza-cloth, with and without --no-pin."""
        def switches(*more):
            seen = []

            def fake(cmd, *_):
                seen.append(cmd)
                return 1, 'stop here'
            with tempfile.TemporaryDirectory() as folder, mock.patch.object(backend_compare, 'run', fake), \
                    mock.patch.object(sys, 'argv', ['x', '--exe', sys.executable, '--scenes', 'sponza-cloth', '--out', folder, *more]), \
                    contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
                backend_compare.main()
            return seen[0]
        self.assertIn('lod0_textures=true', switches())
        self.assertNotIn('lod0_textures=true', switches('--no-pin'))


if __name__ == '__main__':
    unittest.main()
