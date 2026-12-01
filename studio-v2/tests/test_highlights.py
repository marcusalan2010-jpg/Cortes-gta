import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from studio.highlights import analyze


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg é necessário para os testes de mídia.")
class HighlightTests(unittest.TestCase):
    def test_ranks_action_and_retains_lead_in_and_aftermath(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "dois eventos.mp4"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                "color=c=0x303030:size=320x180:rate=24:duration=48", "-f", "lavfi", "-i",
                "testsrc2=size=320x180:rate=24:duration=48", "-f", "lavfi", "-i",
                r"aevalsrc=if(between(t\,31\,39)\,0.57*sin(2*PI*220*t)\,if(between(t\,10\,16)\,0.22*sin(2*PI*220*t)\,0)):s=48000:d=48",
                "-filter_complex", "[0:v][1:v]overlay=enable='between(t,9,17)+between(t,30,40)'[v]",
                "-map", "[v]", "-map", "2:a", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                "-threads", "2", str(source),
            ], check=True)
            updates = []
            clips = analyze(source, {"duration": 48, "has_audio": True}, "ffmpeg", lambda value, _: updates.append(value))
            silent_source = Path(temporary) / "dois eventos sem áudio.mp4"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(source),
                "-map", "0:v:0", "-c", "copy", str(silent_source),
            ], check=True)
            silent_clips = analyze(silent_source, {"duration": 48, "has_audio": False}, "ffmpeg", lambda *_: None)

        self.assertEqual(len(clips), 2)
        self.assertGreaterEqual(clips[0]["score"], clips[1]["score"])
        first, second = sorted(clips, key=lambda clip: clip["start"])
        for clip, onset, finish in [(first, 9, 17), (second, 30, 40)]:
            self.assertLess(clip["start"], onset)
            self.assertGreaterEqual(clip["peak"], onset)
            self.assertLessEqual(clip["peak"], finish)
            self.assertGreater(clip["end"], finish)
            self.assertEqual(clip["beats"], {"setup": clip["start"], "climax": clip["peak"], "resolution": clip["end"]})
        self.assertLess(first["end"], second["start"])
        self.assertEqual(len(silent_clips), 2)
        self.assertTrue(all("Movimento sustentado" in clip["reason"] and "áudio" not in clip["reason"] for clip in silent_clips))
        self.assertEqual(updates, sorted(updates))
        self.assertEqual((updates[0], updates[-1]), (0, 100))

    def test_no_suggestions_for_single_hard_cut_or_loud_audio_only(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "mudança de tela.mp4"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                "color=c=white:size=160x90:rate=24:duration=14", "-f", "lavfi", "-i",
                r"aevalsrc=if(between(t\,5\,8)\,0.8*sin(2*PI*180*t)\,0):s=48000:d=14",
                "-vf", "drawbox=x=20:y=10:w=110:h=70:c=black:t=fill:enable='gte(t,7)'",
                "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-threads", "2", str(source),
            ], check=True)
            clips = analyze(source, {"duration": 14, "has_audio": True}, "ffmpeg", lambda *_: None)

        self.assertEqual(clips, [])


if __name__ == "__main__":
    unittest.main()
