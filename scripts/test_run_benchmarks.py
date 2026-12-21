#!/usr/bin/env python3
"""Regression tests for scripts/run_benchmarks.py bit-exact parity checks.

These tests deliberately use unittest.TestCase assertion methods instead of
Python's bare `assert` statement. Bare `assert` statements are stripped by
`python -O` and `PYTHONOPTIMIZE=1`, which would silently disable the negative
tests here (for example, making empty b"" outputs appear to pass parity).

Run with every interpreter optimization mode:

python3 scripts/test_run_benchmarks.py
python3 -O scripts/test_run_benchmarks.py
PYTHONOPTIMIZE=1 python3 scripts/test_run_benchmarks.py
"""

from __future__ import annotations

import hashlib
import importlib.util
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

# Loading run_benchmarks.py via importlib would otherwise create scripts/__pycache__.
sys.dont_write_bytecode = True


def _ensure_pil_importable() -> None:
    """Install minimal PIL stubs when Pillow is not available."""
    try:
        import PIL  # noqa: F401
        return
    except ImportError:
        pass

    pil = types.ModuleType("PIL")
    pil.__path__ = []
    image = types.ModuleType("PIL.Image")
    image_draw = types.ModuleType("PIL.ImageDraw")
    image_font = types.ModuleType("PIL.ImageFont")
    pil.Image = image
    pil.ImageDraw = image_draw
    pil.ImageFont = image_font
    sys.modules["PIL"] = pil
    sys.modules["PIL.Image"] = image
    sys.modules["PIL.ImageDraw"] = image_draw
    sys.modules["PIL.ImageFont"] = image_font


def _load_run_benchmarks():
    _ensure_pil_importable()
    module_path = Path(__file__).resolve().parent / "run_benchmarks.py"
    module_name = "run_benchmarks_under_test"
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not create module spec for {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


mod = _load_run_benchmarks()


# Shared resolution-sized frames avoid repeated ~34 MB allocations in each test.
F720 = b"\x07" * (1280 * 720 * 3)
F1080 = b"\x07" * (1920 * 1080 * 3)
F4K = b"\x07" * (3840 * 2160 * 3)


def _valid_resolution_pairs() -> list[tuple[bytes, bytes]]:
    return (
        [(F720, F720)] * 5
        + [(F1080, F1080)] * 5
        + [(F4K, F4K)] * 5
    )


def _subprocess_queue_patch(pairs: list[tuple[bytes, bytes]]):
    """Patch subprocess.run to return queued (stage0, o3) stdout pairs."""
    call_index = 0

    def fake_run(cmd, *args, **kwargs):
        nonlocal call_index
        pair_index, side = divmod(call_index, 2)
        if pair_index >= len(pairs):
            raise AssertionError(
                f"subprocess.run called {call_index + 1} times, but only "
                f"{len(pairs)} stdout pair(s) were queued"
            )
        stdout = pairs[pair_index][side]
        call_index += 1
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=0,
            stdout=stdout,
            stderr=b"",
        )

    return mock.patch.object(mod.subprocess, "run", side_effect=fake_run)


class RequireParityTests(unittest.TestCase):
    def test_mismatched_nonempty_outputs_raise_value_error(self):
        with self.assertRaises(ValueError):
            mod.require_parity(b"A", b"B", "mismatch")

    def test_empty_outputs_raise_value_error(self):
        with self.assertRaises(ValueError):
            mod.require_parity(b"", b"", "both empty")

    def test_one_empty_output_raises_value_error(self):
        with self.assertRaises(ValueError):
            mod.require_parity(b"", b"A", "empty reference")
        with self.assertRaises(ValueError):
            mod.require_parity(b"A", b"", "empty candidate")

    def test_identical_nonempty_outputs_pass(self):
        self.assertIsNone(mod.require_parity(b"A", b"A", "single byte"))
        payload = bytes(range(256))
        self.assertIsNone(mod.require_parity(payload, payload, "full byte range"))

    def test_expected_size_constraint(self):
        self.assertIsNone(mod.require_parity(b"abc", b"abc", "x", 3))
        with self.assertRaises(ValueError):
            mod.require_parity(b"abc", b"abc", "x", 6)


class BenchPerSceneTests(unittest.TestCase):
    FRAME = bytes(range(12))
    FRAMES = (15, 120, 150, 215, 285, 345, 488, 520)
    # Frames request through 520 (renderer clamps RENDER bounds to duration), so use 540; expected size stays 12.
    RSCENE_TEXT = "CONFIG 2 2 30 540\nBG 0 540 0 0 0 0 0 0\n"

    def setUp(self):
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        rscene_path = Path(tmpdir.name) / "fixture.rscene"
        rscene_path.write_text(self.RSCENE_TEXT)
        patcher = mock.patch.object(mod, "ELEVEN_RSCENE", rscene_path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_all_frames_matching_returns_eight_rows(self):
        pairs = [(self.FRAME, self.FRAME)] * 8
        expected_sha = hashlib.sha256(self.FRAME).hexdigest()[:16]
        with _subprocess_queue_patch(pairs) as mock_run:
            rows = mod.bench_per_scene()
        self.assertEqual(len(rows), 8)
        self.assertEqual([row["frame"] for row in rows], list(self.FRAMES))
        for row in rows:
            self.assertIs(row["bit_exact"], True)
            self.assertEqual(row["sha256_prefix"], expected_sha)
        self.assertEqual(mock_run.call_count, 16)

    def test_first_frame_mismatch_raises_and_stops(self):
        # Both are 12 bytes with one differing byte (FRAME[-1] is 0x0b vs 0xff), isolating equality from the size check.
        pairs = [(self.FRAME, self.FRAME[:-1] + b"\xff")] + [(self.FRAME, self.FRAME)] * 7
        with _subprocess_queue_patch(pairs) as mock_run:
            with self.assertRaises(ValueError):
                mod.bench_per_scene()
            self.assertEqual(mock_run.call_count, 2)

    def test_first_frame_empty_outputs_raise_and_stop(self):
        pairs = [(b"", b"")] + [(self.FRAME, self.FRAME)] * 7
        with _subprocess_queue_patch(pairs) as mock_run:
            with self.assertRaises(ValueError):
                mod.bench_per_scene()
            self.assertEqual(mock_run.call_count, 2)

    def test_identically_truncated_nonempty_frames_raise(self):
        pairs = [(b"x", b"x")] * 8
        with _subprocess_queue_patch(pairs) as mock_run:
            with self.assertRaises(ValueError):
                mod.bench_per_scene()
            self.assertEqual(mock_run.call_count, 2)

    def test_short_duration_clamps_later_frames_to_empty_and_raises(self):
        short_tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(short_tmpdir.cleanup)
        short_scene_path = Path(short_tmpdir.name) / "short_duration.rscene"
        short_scene_path.write_text("CONFIG 2 2 30 60\nBG 0 60 0 0 0 0 0 0\n")
        # With a 60-frame duration, frame 15 is valid while frames >= 120 clamp to [60, 60) and return empty stdout with exit 0.
        # This mirrors the real renderer for out-of-range RENDER raw bounds.
        pairs = [(self.FRAME, self.FRAME)] + [(b"", b"")] * 7
        with _subprocess_queue_patch(pairs) as mock_run:
            with mock.patch.object(mod, "ELEVEN_RSCENE", short_scene_path):
                with self.assertRaises(ValueError) as ctx:
                    mod.bench_per_scene()
            self.assertIn("empty frame", str(ctx.exception))
            self.assertEqual(mock_run.call_count, 4)


class BenchResolutionsTests(unittest.TestCase):
    def test_all_resolutions_matching_returns_three_rows(self):
        pairs = _valid_resolution_pairs()
        with _subprocess_queue_patch(pairs) as mock_run:
            rows = mod.bench_resolutions()
        self.assertEqual(len(rows), 3)
        self.assertEqual(
            [row["pixels"] for row in rows],
            [1280 * 720, 1920 * 1080, 3840 * 2160],
        )
        for row in rows:
            self.assertIs(row["bit_exact"], True)
        self.assertEqual(mock_run.call_count, 30)

    def test_first_pair_mismatch_raises_and_stops(self):
        pairs = (
            [(b"\x00" * len(F720), b"\x01" * len(F720))]
            + [(F720, F720)] * 4
            + [(F1080, F1080)] * 5
            + [(F4K, F4K)] * 5
        )
        with _subprocess_queue_patch(pairs) as mock_run:
            with self.assertRaises(ValueError):
                mod.bench_resolutions()
            self.assertEqual(mock_run.call_count, 2)

    def test_first_pair_empty_outputs_raise_and_stop(self):
        pairs = (
            [(b"", b"")]
            + [(F720, F720)] * 4
            + [(F1080, F1080)] * 5
            + [(F4K, F4K)] * 5
        )
        with _subprocess_queue_patch(pairs) as mock_run:
            with self.assertRaises(ValueError):
                mod.bench_resolutions()
            self.assertEqual(mock_run.call_count, 2)

    def test_first_pair_identically_truncated_raises_and_stops(self):
        pairs = (
            [(b"short", b"short")]
            + [(F720, F720)] * 4
            + [(F1080, F1080)] * 5
            + [(F4K, F4K)] * 5
        )
        with _subprocess_queue_patch(pairs) as mock_run:
            with self.assertRaises(ValueError):
                mod.bench_resolutions()
            self.assertEqual(mock_run.call_count, 2)

    def test_second_resolution_first_pair_mismatch_raises_and_stops(self):
        # Both 1080p frames are 6,220,800 bytes with one differing byte, isolating equality rather than size.
        pairs = (
            [(F720, F720)] * 5
            + [(F1080, F1080[:-1] + b"\xff")]
            + [(F1080, F1080)] * 4
            + [(F4K, F4K)] * 5
        )
        with _subprocess_queue_patch(pairs) as mock_run:
            with self.assertRaises(ValueError):
                mod.bench_resolutions()
            self.assertEqual(mock_run.call_count, 12)


if __name__ == "__main__":
    unittest.main(verbosity=2)
