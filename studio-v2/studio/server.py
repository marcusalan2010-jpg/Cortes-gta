"""Servidor HTTP de loopback e fila local de processamento."""
from __future__ import annotations

import hmac
import importlib.util
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import quote, unquote, urlsplit
from uuid import uuid4

from . import captions, highlights, media
from .projects import InputError, Library, clean_clip, identifier, number, text_field

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
JOB_KINDS = {"analysis", "preview", "export", "transcribe", "proxy"}
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/studio.css": ("studio.css", "text/css; charset=utf-8"),
          "/studio.js": ("studio.js", "text/javascript; charset=utf-8")}
CHUNK_SIZE = 1024 * 1024
LOG = logging.getLogger("studio")


class Studio:
    def __init__(self, *, directory, ffmpeg, ffprobe, model_dir, native_picker, prefer_gpu):
        self.library = Library(directory)
        self.ffmpeg = ffmpeg
        self.ffprobe = ffprobe
        self.model_dir = model_dir
        self.native_picker = native_picker
        self.prefer_gpu = prefer_gpu
        self.token = secrets.token_urlsafe(32)
        self.pick_lock = Lock()
        self.lock = Lock()
        self.jobs = {}
        self.artifacts = {}
        self.proxies = {}
        self.scratch = tempfile.TemporaryDirectory(prefix="gta-cut-studio-")
        self.cache = Path(self.scratch.name)
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="video")

    @property
    def transcription_available(self):
        required_files = all(
            (self.model_dir / filename).is_file()
            for filename in ("config.json", "model.bin", "tokenizer.json")
        )
        vocabulary = any(
            (self.model_dir / filename).is_file()
            for filename in ("vocabulary.txt", "vocabulary.json")
        )
        return required_files and vocabulary and importlib.util.find_spec("faster_whisper") is not None

    def close(self):
        self.worker.shutdown(wait=True, cancel_futures=True)
        self.scratch.cleanup()

    def open_source(self, path):
        if not path.is_file():
            raise InputError("O arquivo escolhido não está disponível.")
        return self.library.register(path, path.name, media.probe(path, self.ffprobe))

    def pick(self):
        if not self.native_picker:
            raise InputError("Use a opção de importar arquivo pelo navegador.")
        if not self.pick_lock.acquire(blocking=False):
            raise InputError("O seletor de vídeo já está aberto.")
        try:
            dialog = subprocess.run(
                [sys.executable, "-m", "studio.picker"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            if dialog.returncode:
                raise InputError("O seletor não abriu. Importe o arquivo pelo navegador.")
            selected = json.loads(dialog.stdout)
            return self.open_source(Path(selected)) if selected else None
        finally:
            self.pick_lock.release()

    def upload(self, stream, length, filename):
        name = re.split(r"[/\\]", filename)[-1]
        name = text_field(name, 255, "Nome do arquivo").strip()
        if not name:
            raise InputError("Informe o nome do vídeo.")
        media_id = uuid4().hex
        sources = self.library.sources
        ext = Path(name).suffix.lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,8}", ext):
            ext = ".video"
        temporary = sources / f"{media_id}.part"
        final = sources / f"{media_id}{ext}"
        if length >= shutil.disk_usage(sources).free:
            raise InputError("Não há espaço livre suficiente para importar o vídeo.")
        try:
            with temporary.open("xb") as target:
                remaining = length
                while remaining:
                    chunk = stream.read(min(remaining, CHUNK_SIZE))
                    if not chunk:
                        raise InputError("A importação foi interrompida.")
                    target.write(chunk)
                    remaining -= len(chunk)
            metadata = media.probe(temporary, self.ffprobe)
            temporary.replace(final)
            try:
                return self.library.register(final, name, metadata, media_id=media_id, imported=True)
            except Exception:
                final.unlink(missing_ok=True)
                raise
        finally:
            temporary.unlink(missing_ok=True)

    def start_job(self, args):
        kind = args.get("kind")
        if not isinstance(kind, str) or kind not in JOB_KINDS:
            raise InputError("Operação desconhecida.")
        media_id = identifier(args.get("mediaId"))
        _, metadata = self.library.require_media(media_id)
        clip = clean_clip(args.get("clip"), metadata["duration"]) if kind in {
            "preview", "export", "transcribe"
        } else None
        if kind == "transcribe":
            if not metadata["has_audio"]:
                raise InputError("O vídeo não contém uma faixa de áudio.")
            if not self.transcription_available:
                raise InputError("Instale o modelo local de legendas e abra o Studio novamente.")
        job_id = uuid4().hex
        with self.lock:
            active = sum(job["status"] in ("queued", "running") for job in self.jobs.values())
            if active >= 4:
                raise InputError("A fila está ocupada. Aguarde o processamento em andamento.")
            self.jobs[job_id] = {"status": "queued", "progress": 0, "message": "Na fila…"}
        self.worker.submit(self._run_job, job_id, kind, media_id, clip)
        return job_id

    def get_job(self, job_id):
        with self.lock:
            job = self.jobs.get(identifier(job_id))
            return dict(job) if job else None

    def _progress(self, job_id, percent, message):
        with self.lock:
            job = self.jobs[job_id]
            job.update(progress=max(job["progress"], min(99, percent)), message=message)

    def _register_artifact(self, artifact_id, path, download_name=None):
        url = f"/files/{artifact_id}"
        with self.lock:
            self.artifacts[artifact_id] = (path, download_name)
        return url

    def _run_job(self, job_id, kind, media_id, clip):
        def report(percent, message):
            self._progress(job_id, percent, message)

        with self.lock:
            self.jobs[job_id].update(status="running", message="Preparando…")
        try:
            source, metadata = self.library.require_media(media_id)
            if kind == "analysis":
                result = {"clips": highlights.analyze(source, metadata, self.ffmpeg, report)}
            elif kind == "transcribe":
                result = {"captions": captions.transcribe(
                    source, clip, metadata, self.ffmpeg, self.model_dir, report
                )}
            elif kind == "proxy":
                url = self.proxies.get(media_id)
                if not url:
                    path = self.cache / f"{job_id}.mp4"
                    media.build_proxy(source, path, metadata, self.ffmpeg, report)
                    url = self._register_artifact(job_id, path)
                    self.proxies[media_id] = url
                result = {"url": url}
            else:
                preview = kind == "preview"
                path = self.cache / f"{job_id}.mp4"
                encoder = media.render(
                    source, clip, path, metadata, self.ffmpeg,
                    preview=preview, progress=report, allow_nvenc=self.prefer_gpu,
                )
                filename = re.sub(r"[^\w .()-]", "_", clip["title"]).strip(" .")[:100] or "Corte"
                result = {"url": self._register_artifact(
                    job_id, path, None if preview else filename + ".mp4"
                ), "encoder": encoder}
                if not preview:
                    result["filename"] = filename + ".mp4"
        except (InputError, ValueError, RuntimeError, OSError) as error:
            with self.lock:
                self.jobs[job_id].update(status="error", message="Falha no processamento", error=str(error))
        except Exception:
            LOG.exception("Falha na operação %s", kind)
            with self.lock:
                self.jobs[job_id].update(
                    status="error", message="Falha no processamento",
                    error="Ocorreu um erro no processamento. Consulte a janela do Studio.",
                )
        else:
            with self.lock:
                self.jobs[job_id].update(status="done", progress=100, message="Concluído", result=result)


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, app):
        self.app = app
        super().__init__(address, Handler)

    @property
    def origin(self):
        return f"http://127.0.0.1:{self.server_port}"

    @property
    def allowed_hosts(self):
        return {f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def app(self):
        return self.server.app

    def log_message(self, fmt, *args):
        LOG.debug(fmt, *args)

    def _headers(self, status, content_type, length, **extra):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
            "frame-ancestors 'none'; style-src 'self' 'unsafe-inline'; media-src 'self' blob:",
        )
        self.send_header("Cache-Control", "no-store")
        for key, value in extra.items():
            self.send_header(key.replace("_", "-"), str(value))
        self.end_headers()

    def _bytes(self, status, content_type, content):
        self._headers(status, content_type, len(content))
        if self.command != "HEAD":
            self.wfile.write(content)

    def _json(self, value, status=HTTPStatus.OK):
        payload = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._bytes(status, "application/json; charset=utf-8", payload)

    def _error(self, message, status=HTTPStatus.BAD_REQUEST):
        # O cliente pode ter enviado um corpo ainda não lido.
        self.close_connection = True
        self._json({"error": message}, status)

    def _length(self):
        raw = self.headers.get("Content-Length", "")
        if self.headers.get("Transfer-Encoding") or not raw.isascii() or not raw.isdecimal() or len(raw) > 15:
            raise InputError("Envie um arquivo ou corpo de requisição com tamanho conhecido.")
        length = int(raw)
        if length <= 0:
            raise InputError("O arquivo ou corpo da requisição está vazio.")
        return length

    def _body(self):
        length = self._length()
        if length > 8 * CHUNK_SIZE or self.headers.get_content_type() != "application/json":
            raise InputError("Dados da requisição inválidos ou acima do limite.")
        try:
            value = json.loads(self.rfile.read(length))
        except (UnicodeError, json.JSONDecodeError) as error:
            raise InputError("Os dados enviados não são válidos.") from error
        if not isinstance(value, dict):
            raise InputError("Os dados enviados não são válidos.")
        return value

    def _authorized(self, mutation):
        host = self.headers.get("Host", "")
        if host not in self.server.allowed_hosts:
            return False
        if not mutation:
            return True
        origin = self.headers.get("Origin")
        token = self.headers.get("X-Studio-Token", "")
        return (
            (not origin or origin == f"http://{host}")
            and token.isascii()
            and hmac.compare_digest(token, self.app.token)
        )

    def do_HEAD(self):
        self._handle(False)

    def do_GET(self):
        self._handle(False)

    def do_POST(self):
        self._handle(True)

    def _handle(self, mutation):
        try:
            if not self._authorized(mutation):
                self._error("Acesso local não autorizado.", HTTPStatus.FORBIDDEN)
                return
            path = urlsplit(self.path).path
            if mutation:
                self._post(path)
            else:
                self._get(path)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except (InputError, ValueError, RuntimeError) as error:
            self._error(str(error))
        except OSError:
            LOG.exception("Erro de leitura ou gravação")
            self._error("Não foi possível ler ou gravar o arquivo local.", HTTPStatus.INTERNAL_SERVER_ERROR)
        except Exception:
            LOG.exception("Erro na requisição")
            self._error("Erro interno no Studio.", HTTPStatus.INTERNAL_SERVER_ERROR)

    def _get(self, path):
        if path in STATIC:
            filename, content_type = STATIC[path]
            content = (WEB_DIR / filename).read_bytes()
            if path == "/":
                content = content.replace(b"__STUDIO_TOKEN__", self.app.token.encode("ascii"))
            self._bytes(HTTPStatus.OK, content_type, content)
        elif path == "/api/state":
            self._json({
                "projects": self.app.library.summaries(),
                "transcriptionAvailable": self.app.transcription_available,
                "nativePicker": self.app.native_picker,
            })
        elif path.startswith("/api/jobs/"):
            job = self.app.get_job(path.removeprefix("/api/jobs/"))
            if job is None:
                self._error("Operação não encontrada.", HTTPStatus.NOT_FOUND)
            else:
                self._json(job)
        elif path.startswith("/api/projects/"):
            project = self.app.library.get_project(path.removeprefix("/api/projects/"))
            self._json({"project": project})
        elif path.startswith("/media/"):
            media_id = path.removeprefix("/media/")
            record = self.app.library.media_record(media_id)
            source, _ = self.app.library.require_original(record)
            detected = mimetypes.guess_type(record["name"])[0]
            content_type = detected if detected and detected.startswith("video/") else "application/octet-stream"
            self._stream(source, content_type)
        elif path.startswith("/files/"):
            artifact_id = identifier(path.removeprefix("/files/"))
            with self.app.lock:
                artifact = self.app.artifacts.get(artifact_id)
            if artifact is None:
                self._error("Arquivo de saída não encontrado.", HTTPStatus.NOT_FOUND)
            else:
                source, name = artifact
                self._stream(source, "video/mp4", name)
        else:
            self._error("Página não encontrada.", HTTPStatus.NOT_FOUND)

    def _post(self, path):
        if path == "/api/upload":
            self.connection.settimeout(90)
            name = unquote(self.headers.get("X-File-Name", ""), errors="strict")
            item = self.app.upload(self.rfile, self._length(), name)
            self._json({"media": item}, HTTPStatus.CREATED)
        elif path == "/api/pick":
            self._body()
            self._json({"media": self.app.pick()})
        elif path == "/api/jobs":
            self._json({"jobId": self.app.start_job(self._body())}, HTTPStatus.ACCEPTED)
        elif path == "/api/captions/srt":
            values = self._body()
            duration = number(values.get("duration"), "Duração")
            raw = text_field(values.get("text"), 1024 * 1024, "Conteúdo SRT")
            if duration <= 0:
                raise InputError("A duração do corte deve ser positiva.")
            self._json({"captions": captions.parse_srt(raw, duration)})
        elif path == "/api/projects":
            self._json({"project": self.app.library.save(self._body())})
        elif re.fullmatch(r"/api/projects/[^/]+/relink", path):
            project_id = path.split("/")[3]
            project = self.app.library.relink(project_id, self._body().get("mediaId"))
            self._json({"project": project})
        else:
            self._error("Operação não encontrada.", HTTPStatus.NOT_FOUND)

    def _stream(self, source, content_type, name=None):
        with source.open("rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            requested = self.headers.get("Range")
            start, end = 0, size - 1
            headers = {"Accept_Ranges": "bytes"}
            status = HTTPStatus.OK
            if requested:
                match = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", requested)
                if match and match[1]:
                    start = int(match[1])
                    end = min(end, int(match[2])) if match[2] else end
                elif match and match[2]:
                    start = max(0, size - int(match[2]))
                else:
                    start = size
                if start > end or start >= size:
                    self._headers(
                        HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, content_type, 0,
                        Content_Range=f"bytes */{size}", **headers,
                    )
                    return
                headers["Content_Range"] = f"bytes {start}-{end}/{size}"
                status = HTTPStatus.PARTIAL_CONTENT
            if name:
                headers["Content_Disposition"] = f"attachment; filename=corte.mp4; filename*=UTF-8''{quote(name, safe='')}"
            length = end - start + 1
            self._headers(status, content_type, length, **headers)
            if self.command == "HEAD":
                return
            handle.seek(start)
            while length:
                chunk = handle.read(min(CHUNK_SIZE, length))
                if not chunk:
                    self.close_connection = True
                    break
                self.wfile.write(chunk)
                length -= len(chunk)
