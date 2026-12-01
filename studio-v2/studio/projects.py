"""Arquivo local de projetos e referências a mídias."""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
from pathlib import Path
from threading import RLock
from uuid import uuid4
from datetime import datetime, timezone


class InputError(ValueError):
    """Erro de entrada com mensagem para a interface."""


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", value):
        raise InputError("Identificador inválido.")
    return value


def number(value, label):
    if isinstance(value, (float, int)) and not isinstance(value, bool):
        try:
            if math.isfinite(value):
                return float(value)
        except OverflowError:
            pass
    raise InputError(f"{label}: informe um número válido.")


def text_field(value, limit, label):
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise InputError(f"{label}: use até {limit} caracteres.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise InputError(f"{label}: o texto contém caracteres inválidos.") from error
    return value


def objects(value, limit, label):
    if not isinstance(value, list) or len(value) > limit or any(
        not isinstance(item, dict) for item in value
    ):
        raise InputError(f"{label}: lista inválida ou acima do limite de {limit} itens.")
    return value


def interval(item, lower, upper, label):
    start = number(item.get("start"), label)
    end = number(item.get("end"), label)
    if start < lower or end > upper + 0.001 or end <= start or start >= upper:
        raise InputError(f"{label}: início e fim precisam estar dentro da duração disponível.")
    return start, min(end, upper)


def clean_clip(value, duration):
    if not isinstance(value, dict):
        raise InputError("Selecione um corte.")
    start, end = interval(value, 0, duration, "Corte")
    if end - start < 0.08 - 1e-8:
        raise InputError("O corte deve ter pelo menos 0,08 s.")
    pan = number(value.get("pan", 0.5), "Posição do enquadramento")
    if not 0 <= pan <= 1:
        raise InputError("A posição do enquadramento está fora do limite.")
    result = {
        "id": identifier(value.get("id")),
        "title": text_field(value.get("title", ""), 160, "Título").strip() or "Corte",
        "start": start,
        "end": end,
        "pan": pan,
        "peak": None,
        "score": None,
        "reason": text_field(value.get("reason", ""), 500, "Descrição"),
        "captions": [],
    }
    if value.get("peak") is not None:
        peak = number(value["peak"], "Pico")
        if start <= peak <= end:
            result["peak"] = peak
    if value.get("score") is not None:
        result["score"] = min(100, max(0, number(value["score"], "Nota")))
    if isinstance(value.get("beats"), dict):
        points = {}
        for key in ("setup", "climax", "resolution"):
            if key in value["beats"]:
                points[key] = max(start, min(end, number(value["beats"][key], "Marco")))
        if points:
            result["beats"] = points

    for item in objects(value.get("captions", []), 2000, "Legendas"):
        a, b = interval(item, 0, end - start, "Legenda")
        caption = {
            "id": identifier(item.get("id")),
            "start": a,
            "end": b,
            "text": text_field(item.get("text", ""), 500, "Texto da legenda"),
            "words": [],
        }
        for word in objects(item.get("words", []), 150, "Palavras da legenda"):
            w_start, w_end = interval(word, max(0, a - 0.001), b, "Palavra da legenda")
            caption["words"].append({
                "start": max(a, w_start),
                "end": w_end,
                "text": text_field(word.get("text", ""), 500, "Palavra"),
            })
        result["captions"].append(caption)
    result["captions"].sort(key=lambda item: item["start"])
    return result


def _replace_json(path, value):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False
        ) as target:
            temporary = Path(target.name)
            json.dump(value, target, ensure_ascii=False, allow_nan=False, indent=2)
            target.write("\n")
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise InputError("O arquivo de dados do Studio não pôde ser lido.") from error


def _signature(path):
    stat = path.stat()
    return {"size": stat.st_size, "modified": stat.st_mtime_ns}


class Library:
    def __init__(self, directory):
        self.base = directory
        self.sources = directory / "sources"
        self.media = directory / "media"
        self.projects = directory / "projects"
        self.lock = RLock()
        for path in (self.sources, self.media, self.projects):
            path.mkdir(parents=True, exist_ok=True)

    def register(self, source, name, metadata, *, media_id=None, imported=False):
        media_id = media_id or uuid4().hex
        record = {
            "id": media_id,
            "name": name,
            "path": source.name if imported else str(source.resolve()),
            "imported": imported,
            "signature": _signature(source),
            "metadata": metadata,
        }
        _replace_json(self.media / f"{media_id}.json", record)
        return self.present_media(record)

    def media_record(self, media_id):
        return _read_json(self.media / f"{identifier(media_id)}.json")

    def source_path(self, record):
        path = Path(record["path"])
        return self.sources / path.name if record["imported"] else path

    def is_available(self, record):
        if record is None:
            return False
        try:
            path = self.source_path(record)
            return path.is_file() and _signature(path) == record["signature"]
        except OSError:
            return False

    def require_media(self, media_id):
        return self.require_original(self.media_record(media_id))

    def require_original(self, record):
        if not self.is_available(record):
            raise InputError("A mídia de origem não está disponível ou foi alterada. Vincule o vídeo novamente.")
        return self.source_path(record), record["metadata"]

    @staticmethod
    def present_media(record):
        data = record["metadata"]
        return {
            "id": record["id"],
            "name": record["name"],
            "url": f"/media/{record['id']}",
            **{key: data[key] for key in ("duration", "width", "height", "has_audio", "fps")},
        }

    def summaries(self):
        result = []
        with self.lock:
            for path in sorted(self.projects.glob("*.json")):
                try:
                    data = _read_json(path)
                    if data:
                        result.append({key: data[key] for key in ("id", "name", "updated")})
                except (InputError, KeyError, TypeError):
                    continue
        return sorted(result, key=lambda item: item["updated"], reverse=True)

    def _project(self, project_id):
        data = _read_json(self.projects / f"{identifier(project_id)}.json")
        if not data or data.get("version") != 2:
            raise InputError("Projeto não encontrado.")
        return data

    def _present_project(self, data):
        record = self.media_record(data["mediaId"])
        return {
            "id": data["id"],
            "name": data["name"],
            "sourceName": data["sourceName"],
            "media": self.present_media(record) if self.is_available(record) else None,
            "clips": data["clips"],
            "selectedId": data["selectedId"],
            "updated": data["updated"],
        }

    def get_project(self, project_id):
        with self.lock:
            return self._present_project(self._project(project_id))

    def save(self, value):
        with self.lock:
            project_id = value.get("id")
            if project_id:
                self._project(project_id)
            else:
                project_id = uuid4().hex
            record = self.media_record(value.get("mediaId"))
            _, metadata = self.require_original(record)
            clips = [
                clean_clip(clip, metadata["duration"])
                for clip in objects(value.get("clips", []), 999, "Cortes")
            ]
            ids = {clip["id"] for clip in clips}
            if len(ids) != len(clips):
                raise InputError("Cada corte precisa de um identificador diferente.")
            selected = value.get("selectedId")
            data = {
                "version": 2,
                "id": project_id,
                "name": text_field(value.get("name", ""), 120, "Nome do projeto").strip(),
                "updated": datetime.now(timezone.utc).isoformat(),
                "mediaId": record["id"],
                "sourceName": record["name"],
                "sourceDuration": metadata["duration"],
                "clips": clips,
                "selectedId": selected if isinstance(selected, str) and selected in ids else None,
            }
            if not data["name"]:
                raise InputError("Dê um nome ao projeto.")
            _replace_json(self.projects / f"{project_id}.json", data)
            return self._present_project(data)

    def relink(self, project_id, media_id):
        with self.lock:
            data = self._project(project_id)
            record = self.media_record(media_id)
            _, metadata = self.require_original(record)
            if abs(metadata["duration"] - data["sourceDuration"]) > 1:
                raise InputError("O vídeo tem uma duração diferente da mídia original do projeto.")
            return self.save({**data, "mediaId": media_id})


def default_directory():
    if os.name == "nt":
        return Path(os.getenv("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "GTA Cut Studio 2.0"
    return Path(os.getenv("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "gta-cut-studio-2"
