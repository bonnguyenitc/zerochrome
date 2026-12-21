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

    def test_preview_needs_tsx_but_no_native_build(self):
        result = self.cli("preview", self.repo / SCENE, "output.png", "--comp", "Example")
        self.assertEqual(result.returncode, 2)
        self.assertIn(".tsx", result.stderr)
        result = self.cli("preview", "input.tsx", "out.mp4", "--comp", "Example")
        self.assertIn("TSX compiler missing", result.stderr)

    @unittest.skipUnless(shutil.which("node"), "requires Node.js")
    def test_preview_forwards_args_and_exit_code(self):
        script = self.repo / "tools/tsx_compiler/cli.mjs"
        script.parent.mkdir(parents=True)
        script.write_text("console.log(JSON.stringify(process.argv.slice(2)));process.exitCode=7;")
        props = json.dumps({"title": "It's live"})
        result = self.cli("preview", "input file.tsx", "new video.mp4", "--composition", "Example",
                          "--frames", "4-18", "--props", props, "--font-mono", "one two.ttf", "--muted",
                          REMOTION_RATTLE_BIN="/missing/native/renderer")
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(json.loads(result.stdout), [
            "preview", "input file.tsx", "--out", "new video.mp4", "--comp", "Example",
            "--frames", "4-18", "--props", props, "--font-mono", "one two.ttf", "--muted",
        ])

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

    def render_json(self, *args, **env):
        props = {"width": 160, "height": 90, "duration": 4}
        (self.cwd / "props.json").write_text(json.dumps(props))
        return self.cli("render", "props.json", "out.mp4", "--engine-bin", MOCK, *args, **env)

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_json_rejects_partial_frame_and_preserves_output(self):
        out = self.cwd / "out.mp4"
        out.write_bytes(b"previous render")
        result = self.render_json(MOCK_TRUNCATE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("expected 172800 bytes, got 172799", result.stderr)
        self.assertNotIn("4/4 frames", result.stdout)
        self.assertEqual(out.read_bytes(), b"previous render")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
    def test_json_subrange(self):
        result = self.render_json("--frames", "1-3")
        self.assertEqual(result.returncode, 0, result.stderr)
        frames = subprocess.check_output([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=nb_frames", "-of", "csv=p=0", self.cwd / "out.mp4",
        ], timeout=15)
        self.assertEqual(int(frames), 2)

    def test_json_rejects_range_past_duration(self):
        result = self.render_json("--frames", "2-5")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("exceeds duration", result.stderr)
        self.assertFalse((self.cwd / "out.mp4").exists())

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_json_engine_failure(self):
        result = self.render_json(MOCK_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ERR_MOCK_FAIL", result.stderr)
        self.assertFalse((self.cwd / "out.mp4").exists())
        self.assertEqual(list(self.cwd.glob(".rr-*")), [])

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_json_encoder_failure(self):
        result = self.render_json("--pixel-format", "invalid_pixel_format")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ffmpeg failed", result.stderr)
        self.assertFalse((self.cwd / "out.mp4").exists())

    def test_missing_engine(self):
        result = self.cli("render", self.repo / SCENE, "out.mp4", "--o3")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("remotion-rattle", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_requested_audio_must_succeed(self):
        args = ("render", self.repo / SCENE, "out.mp4", "--engine-bin", MOCK,
                "--frames", "0-2", "--asset-root", self.repo)
        result = self.cli(*args, MOCK_FAIL_AUDIO="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ERR_MOCK_AUDIO", result.stderr)
        self.assertFalse((self.cwd / "out.mp4").exists())
        muted = self.cli(*args, "--muted", MOCK_FAIL_AUDIO="1")
        self.assertEqual(muted.returncode, 0, muted.stderr)

    def test_truncated_audio_is_rejected_before_encoding(self):
        result = self.cli("render", self.repo / SCENE, "out.mp4", "--engine-bin", MOCK,
                          "--frames", "0-2", "--asset-root", self.repo, MOCK_TRUNCATE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("truncated audio", result.stderr)
        self.assertFalse((self.cwd / "out.mp4").exists())


if __name__ == "__main__":
    unittest.main()
