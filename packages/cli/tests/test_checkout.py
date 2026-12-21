"""CLI regressions using an isolated checkout and the P0 mock engine."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[3]
CLI = Path("packages/cli/bin/remotion-rattle")
SDK = Path("sdk/python/remotion_rattle/__init__.py")
MOCK = ROOT / "tests/p0/scripts/mock-remotion-rattle"
SCENE = Path("examples/product_launch.rscene")


class CheckoutTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name)
        self.repo = self.cwd / "fresh checkout"
        for path in (CLI, SDK, SCENE, Path("examples/assets/logo.ppm")):
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / path, self.repo / path)

    def cli(self, *args, **env):
        return subprocess.run(
            [sys.executable, "-I", "-S", self.repo / CLI, *args],
            cwd=self.cwd, env={"PATH": os.environ["PATH"], **env},
            text=True, capture_output=True, timeout=30,
        )

    def test_unbuilt_checkout(self):
        help_result = self.cli("--help")
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        result = self.cli("compositions", self.repo / SCENE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [{
            "id": "product_launch", "width": 640, "height": 360,
            "fps": 30, "durationInFrames": 120,
        }])

    def test_explicit_root_without_stage0(self):
        (self.repo / SDK).unlink()
        sdk = self.cwd / "override" / SDK
        sdk.parent.mkdir(parents=True)
        shutil.copy2(ROOT / SDK, sdk)
        result = self.cli("compositions", self.repo / SCENE,
                          REMOTION_RATTLE_ROOT=str(self.cwd / "override"))
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_quick_start_o3_only(self):
        engine = self.repo / "build/remotion-rattle-o3"
        engine.parent.mkdir()
        shutil.copy2(MOCK, engine)
        result = self.cli("render", self.repo / SCENE, "out.mp4", "--o3",
                          "--asset-root", self.repo, "--concurrency", "4", "--frames", "0-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        probe = subprocess.check_output([
            "ffprobe", "-v", "error", "-show_entries", "stream=codec_name,nb_frames",
            "-of", "json", self.cwd / "out.mp4",
        ], timeout=15)
        streams = {s["codec_name"]: s for s in json.loads(probe)["streams"]}
        self.assertEqual(int(streams["h264"]["nb_frames"]), 8)
        self.assertIn("aac", streams)


if __name__ == "__main__":
    unittest.main()
