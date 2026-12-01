import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from studio.media import probe, render


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Requer FFmpeg e FFprobe")
class MediaTests(unittest.TestCase):
    def test_live_webm_recovers_duration_and_seeks_into_cut(self):
        with tempfile.TemporaryDirectory(prefix="gta-midia-") as folder:
            source = Path(folder) / "Gravação da sessão.webm"
            output = Path(folder) / "Prévia da sessão.mp4"
            subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=black:s=320x180:r=12:d=3",
                 "-vf", "drawbox=color=white:t=fill:enable='gte(t,1.5)'", "-c:v", "libvpx", "-threads:v", "2",
                 "-g", "12", "-live", "1", str(source)],
                check=True, capture_output=True, timeout=30,
            )
            result = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=duration",
                 "-of", "json", str(source)],
                check=True, capture_output=True, timeout=30,
            )
            raw = json.loads(result.stdout)
            self.assertIn(raw["format"].get("duration"), (None, "N/A"))
            self.assertIn(raw["streams"][0].get("duration"), (None, "N/A"))

            metadata = probe(source, "ffprobe")
            self.assertAlmostEqual(metadata["duration"], 3, delta=0.02)
            self.assertAlmostEqual(metadata["fps"], 12, delta=0.05)
            clip = {"start": 2, "end": 2.75, "pan": 0.5}
            render(source, clip, output, metadata, "ffmpeg", preview=True, progress=lambda *_: None)

            frame = subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-i", str(output), "-frames:v", "1", "-vf", "scale=2:2",
                 "-pix_fmt", "rgb24", "-c:v", "rawvideo", "-threads:v", "1", "-f", "rawvideo", "pipe:1"],
                check=True, capture_output=True, timeout=30,
            ).stdout
            self.assertEqual(len(frame), 12)
            self.assertGreater(min(frame), 225)


if __name__ == "__main__":
    unittest.main()
