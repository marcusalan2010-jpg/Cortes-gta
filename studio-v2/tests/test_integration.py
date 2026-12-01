"""Testes do fluxo local com arquivos reais de vídeo, FFmpeg e HTTP."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
VIDEO_DURATION = 52
EVENT_START = 21
EVENT_END = 30


def ffmpeg_fixture(destination: Path) -> None:
    """Gera ação audiovisual central, fundo estático e um pico isolado de áudio."""
    audio = (
        r"0.003*sin(2*PI*200*t)+between(t\,21\,30)*"
        r"(0.07+0.27*pow(abs(sin(2*PI*1.7*t))\,18))*sin(2*PI*600*t)"
        r"+between(t\,43\,43.18)*0.8*sin(2*PI*800*t)"
    )
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"color=0x702020:size=640x360:rate=24:d={VIDEO_DURATION}",
            "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=24:d={VIDEO_DURATION}",
            "-f", "lavfi", "-i", f"aevalsrc={audio}:sample_rate=48000:d={VIDEO_DURATION}",
            "-filter_complex_threads", "1", "-filter_complex",
            f"[0:v]drawbox=x=iw/2:y=0:w=iw/2:h=ih:color=0x1e3c80:t=fill[base];"
            f"[base][1:v]overlay=enable='between(t,{EVENT_START},{EVENT_END})'[video]",
            "-map", "[video]", "-map", "2:a", "-c:v", "libx264", "-threads", "2",
            "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
            "-movflags", "+faststart", str(destination),
        ],
        check=True, timeout=90,
    )


def probe(path: Path) -> dict:
    data = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path),
    ], timeout=20)
    return json.loads(data)


def rgb_at(path: Path, seconds: float, filters: str) -> bytes:
    return subprocess.check_output([
        "ffmpeg", "-v", "error", "-ss", str(seconds), "-i", str(path),
        "-filter_threads", "1", "-vf", filters, "-an", "-frames:v", "1",
        "-c:v", "rawvideo", "-threads", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
    ], timeout=30)


class StudioServer:
    def __init__(self, data: Path, log: Path, *, cpu=True):
        self.log = log
        encoder_option = ["--cpu"] if cpu else []
        with log.open("wb") as stream:
            self.process = subprocess.Popen(
                [
                    sys.executable, "-u", "-m", "studio", "--port", "0", "--no-browser",
                    "--no-native-picker", "--data-dir", str(data), *encoder_option,
                ],
                cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT,
            )
        try:
            self.wait_for_start()
        except BaseException:
            self.stop()
            raise

    def wait_for_start(self):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            output = self.log.read_text("utf-8", errors="replace")
            match = re.search(r"http://127\.0\.0\.1:\d+", output)
            if match:
                self.base_url = match.group()
                html = self.read("/").decode()
                token = re.search(r'<meta\b[^>]*name=["\']studio-token["\'][^>]*content=["\']([^"\']+)', html)
                if not token or token.group(1) == "__STUDIO_TOKEN__":
                    raise AssertionError("O documento não contém um token de sessão válido.")
                self.token = token.group(1)
                return
            if self.process.poll() is not None:
                break
            time.sleep(0.1)
        raise AssertionError(f"O servidor não iniciou.\n{self.log.read_text('utf-8', errors='replace')}")

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)

    def request(self, path, *, method="GET", payload=None, headers=None):
        origin = urlsplit(path)
        if origin.netloc and origin.netloc != urlsplit(self.base_url).netloc:
            raise AssertionError(f"URL fora do serviço local: {path}")
        target = path if origin.netloc else self.base_url + path
        request_headers = dict(headers or {})
        if method == "POST":
            request_headers.setdefault("X-Studio-Token", self.token)
            request_headers.setdefault("Origin", self.base_url)
        if isinstance(payload, dict):
            payload = json.dumps(payload).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        return urlopen(Request(target, data=payload, headers=request_headers, method=method), timeout=30)

    def read(self, path, **kwargs):
        with self.request(path, **kwargs) as response:
            return response.read()

    def json(self, path, payload=None):
        method = "GET" if payload is None else "POST"
        return json.loads(self.read(path, method=method, payload=payload))

    def upload(self, source: Path) -> dict:
        media = json.loads(self.read(
            "/api/upload", method="POST", payload=source.read_bytes(),
            headers={"X-File-Name": quote(source.name), "Content-Type": "video/mp4"},
        ))
        return media["media"]

    def job(self, kind, media_id, clip=None):
        request = {"kind": kind, "mediaId": media_id}
        if clip is not None:
            request["clip"] = clip
        job_id = self.json("/api/jobs", request)["jobId"]
        deadline = time.monotonic() + 150
        status = {}
        while time.monotonic() < deadline:
            status = self.json(f"/api/jobs/{job_id}")
            if status["status"] == "done":
                return status["result"]
            if status["status"] == "error":
                raise AssertionError(f"Tarefa {kind} falhou: {status}")
            time.sleep(0.15)
        raise AssertionError(f"Tarefa {kind} não terminou: {status}")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg e FFprobe necessários")
class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(prefix="gta-cut-studio-teste-")
        cls.addClassCleanup(directory.cleanup)
        cls.temp = Path(directory.name)
        cls.source = cls.temp / "Gravação de teste.mp4"
        ffmpeg_fixture(cls.source)
        cls.server = StudioServer(cls.temp / "data", cls.temp / "servidor.log")
        cls.addClassCleanup(cls.server.stop)
        cls.media = cls.server.upload(cls.source)

    def clip(self, **overrides):
        clip = {
            "id": uuid.uuid4().hex, "title": "Manobra à esquerda", "start": 2.25, "end": 8.5,
            "peak": None, "score": None, "reason": "", "pan": 0, "captions": [],
        }
        clip.update(overrides)
        return clip

    def test_analise_prioriza_acao_com_contexto(self):
        self.assertEqual(self.media["name"], self.source.name)
        self.assertAlmostEqual(self.media["duration"], VIDEO_DURATION, delta=0.13)
        self.assertTrue(self.media["has_audio"])
        result = self.server.job("analysis", self.media["id"])["clips"]
        self.assertEqual(len(result), 1, result)
        highlight = result[0]
        self.assertLess(highlight["start"], EVENT_START, highlight)
        self.assertGreater(highlight["end"], EVENT_END, highlight)
        self.assertGreaterEqual(highlight["peak"], EVENT_START - 1, highlight)
        self.assertLessEqual(highlight["peak"], EVENT_END + 1, highlight)
        self.assertTrue(highlight["reason"], highlight)

    def test_reproducao_por_intervalo_e_protecao_de_post(self):
        with self.server.request(self.media["url"], headers={"Range": "bytes=0-31"}) as response:
            self.assertEqual(response.status, 206)
            self.assertEqual(response.headers["Content-Range"], f"bytes 0-31/{self.source.stat().st_size}")
            with self.source.open("rb") as stream:
                self.assertEqual(response.read(), stream.read(32))
        with self.assertRaises(HTTPError) as error:
            self.server.read("/api/projects", method="POST", payload={}, headers={"X-Studio-Token": "incorreto"})
        self.assertEqual(error.exception.code, 403)

    def test_proxy_gera_reproducao_compativel(self):
        proxy = self.server.job("proxy", self.media["id"])
        path = self.temp / "proxy.mp4"
        path.write_bytes(self.server.read(proxy["url"]))
        metadata = probe(path)
        video = next(stream for stream in metadata["streams"] if stream["codec_type"] == "video")
        self.assertEqual(video["codec_name"], "h264")
        self.assertEqual(video["width"] * 9, video["height"] * 16)
        self.assertAlmostEqual(float(metadata["format"]["duration"]), VIDEO_DURATION, delta=0.2)

    def test_previa_e_mp4_com_reenquadramento_e_legenda_dinamica(self):
        duration = 6.25
        captions = self.server.json("/api/captions/srt", {
            "duration": duration,
            "text": "1\n00:00:01,000 --> 00:00:03,000\nA manobra começou.\n",
        })["captions"]
        self.assertEqual(len(captions), 1)
        captions[0]["text"] = "Mudança de direção!"
        captions[0]["words"] = [
            {"start": 1.0, "end": 1.7, "text": "Mudança"},
            {"start": 1.7, "end": 2.1, "text": "de"},
            {"start": 2.1, "end": 3.0, "text": "direção!"},
        ]
        clip = self.clip(captions=captions)

        def yellow_center(frame):
            pixels = []
            for pixel, (red, green, blue) in enumerate(zip(frame[0::3], frame[1::3], frame[2::3])):
                if red > 185 and green > 155 and blue < 130:
                    pixels.append(pixel % 270)
            self.assertGreater(len(pixels), 30, "Falta o destaque amarelo da palavra ativa")
            return sum(pixels) / len(pixels)
        for operation in ("preview", "export"):
            result = self.server.job(operation, self.media["id"], clip)
            self.assertTrue(result["encoder"])
            path = self.temp / f"{operation}.mp4"
            path.write_bytes(self.server.read(result["url"]))
            media = probe(path)
            video = next(stream for stream in media["streams"] if stream["codec_type"] == "video")
            audio = next(stream for stream in media["streams"] if stream["codec_type"] == "audio")
            self.assertEqual(video["width"] * 16, video["height"] * 9)
            self.assertEqual(video["codec_name"], "h264")
            self.assertEqual(video["pix_fmt"], "yuv420p")
            self.assertEqual(audio["codec_name"], "aac")
            self.assertAlmostEqual(float(media["format"]["duration"]), duration, delta=0.13)
            if operation == "export":
                self.assertEqual((video["width"], video["height"]), (1080, 1920))
                self.assertTrue(result["filename"].endswith(".mp4"))
            before = rgb_at(path, 0.5, "scale=270:480")
            during = rgb_at(path, 2.2, "scale=270:480")
            after = rgb_at(path, 4.0, "scale=270:480")
            self.assertEqual(len(during), 270 * 480 * 3)
            changed = sum(abs(first - second) > 25 for first, second in zip(before, during))
            self.assertGreater(changed, 1500, "A legenda não aparece durante o intervalo")
            first_word = rgb_at(path, 1.2, "scale=270:480")
            self.assertLess(yellow_center(first_word) + 20, yellow_center(during))
            residual = sum(abs(first - second) > 25 for first, second in zip(before, after))
            self.assertLess(residual, 50, "A legenda permanece após o intervalo")
            red, _, blue = rgb_at(path, 0.5, "crop=2:2:iw/2:ih/2")[:3]
            self.assertGreater(red, blue + 40)

        other_frame = self.server.job("preview", self.media["id"], self.clip(pan=1))
        path = self.temp / "pan-direita.mp4"
        path.write_bytes(self.server.read(other_frame["url"]))
        red, _, blue = rgb_at(path, 0.5, "crop=2:2:iw/2:ih/2")[:3]
        self.assertGreater(blue, red + 40)

    def test_projeto_persiste_em_novo_servidor(self):
        clip = self.clip(
            start=11.25, end=22.75, pan=0.3,
            captions=[{"id": uuid.uuid4().hex, "start": 1, "end": 2, "text": "Já foi!", "words": []}],
        )
        data = self.temp / "projetos"
        writer = StudioServer(data, self.temp / "gravacao.log")
        try:
            media = writer.upload(self.source)
            project = writer.json("/api/projects", {
                "name": "Projeto de revisão", "mediaId": media["id"],
                "clips": [clip], "selectedId": clip["id"],
            })["project"]
        finally:
            writer.stop()
        reader = StudioServer(data, self.temp / "restauracao.log")
        try:
            self.assertIn(project["id"], {item["id"] for item in reader.json("/api/state")["projects"]})
            restored = reader.json(f"/api/projects/{project['id']}")["project"]
            self.assertEqual(restored["name"], "Projeto de revisão")
            self.assertEqual(restored["sourceName"], self.source.name)
            self.assertEqual(restored["media"]["name"], self.source.name)
            self.assertEqual(restored["selectedId"], clip["id"])
            self.assertEqual(restored["clips"][0]["start"], 11.25)
            self.assertEqual(restored["clips"][0]["end"], 22.75)
            self.assertEqual(restored["clips"][0]["pan"], 0.3)
            self.assertEqual(restored["clips"][0]["captions"][0]["text"], "Já foi!")
            with reader.request(restored["media"]["url"], headers={"Range": "bytes=0-15"}) as response:
                self.assertEqual(response.status, 206)

            moved = next((data / "sources").iterdir())
            moved.rename(moved.with_suffix(".moved"))
            missing = reader.json(f"/api/projects/{project['id']}")["project"]
            self.assertIsNone(missing["media"])
            replacement = reader.upload(self.source)
            repaired = reader.json(f"/api/projects/{project['id']}/relink", {
                "mediaId": replacement["id"],
            })["project"]
            self.assertEqual(repaired["media"]["id"], replacement["id"])
            self.assertEqual(repaired["clips"], restored["clips"])
        finally:
            reader.stop()


if __name__ == "__main__":
    unittest.main()
