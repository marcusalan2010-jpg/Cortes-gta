"""Import timed captions or generate word timings with a fully local model."""

from __future__ import annotations

import math
import os
from pathlib import Path
import re
import subprocess
from uuid import uuid4

from .media import INPUT_OPTIONS, NO_WINDOW, Progress, audio_map, ffmpeg_binary


_TIMECODE = r"(\d{1,6}):([0-5]\d):([0-5]\d)[,.](\d{1,3})"
_TIMING = re.compile(rf"^\s*{_TIMECODE}\s*-->\s*{_TIMECODE}(?:\s+.*)?$")
_STYLE_TAG = re.compile(r"</?(?:i|b|u|font)(?:\s[^>]*)?>", re.IGNORECASE)
_WINDOW_SECONDS = 90
_WINDOW_PADDING = 1.5


def _timestamp(parts):
    hours, minutes, seconds, fraction = parts
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(fraction.ljust(3, "0")) / 1000


def parse_srt(text: str, duration: float) -> list[dict]:
    """Read SubRip cues and trim them to the selected cut's duration."""
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("O corte precisa ter uma duração válida.")
    cleaned = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not cleaned or "\x00" in cleaned:
        raise ValueError("O arquivo SRT está vazio ou usa uma codificação inválida.")
    cues = []
    for block in re.split(r"\n[ \t]*\n+", cleaned):
        lines = block.splitlines()
        if lines[0].strip().isdigit():
            lines = lines[1:]
        match = _TIMING.fullmatch(lines[0]) if lines else None
        if not match:
            raise ValueError("O arquivo SRT contém um bloco sem marcação de tempo válida.")
        start = _timestamp(match.groups()[:4])
        end = _timestamp(match.groups()[4:])
        if end <= start:
            raise ValueError("O fim de cada legenda SRT precisa vir depois do início.")
        caption = _STYLE_TAG.sub("", "\n".join(lines[1:])).strip()
        if caption and start < duration:
            cues.append({"id": uuid4().hex, "start": start, "end": min(end, duration), "text": caption, "words": []})
    return sorted(cues, key=lambda cue: (cue["start"], cue["end"]))


def _read_model(model_dir):
    model_dir = model_dir.resolve()
    required = ("model.bin", "config.json", "tokenizer.json")
    if not all((model_dir / name).is_file() for name in required) or not any(
        (model_dir / name).is_file() for name in ("vocabulary.txt", "vocabulary.json")
    ):
        raise RuntimeError("Modelo local de legendas ausente ou incompleto. Execute a instalação opcional de legendas.")
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    try:
        import onnxruntime
        from faster_whisper import WhisperModel
    except (ImportError, OSError) as exc:
        raise RuntimeError("A transcrição local requer a instalação opcional de legendas.") from exc
    onnxruntime.disable_telemetry_events()
    try:
        return WhisperModel(
            str(model_dir), device="cpu", compute_type="int8", cpu_threads=4, num_workers=1, local_files_only=True,
        )
    except Exception as exc:
        raise RuntimeError("Não foi possível carregar o modelo local de legendas. Verifique os arquivos do modelo.") from exc


def _extract_audio(source, ffmpeg, metadata, start, duration):
    command = [
        ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-ss", f"{start:.6f}",
        "-threads", "2", *INPUT_OPTIONS, "-i", str(source.resolve()), "-t", f"{duration:.6f}",
        "-map", audio_map(metadata), "-vn", "-sn", "-dn", "-ac", "1", "-c:a", "pcm_f32le",
        "-af", "aresample=16000:async=1:first_pts=0", "-f", "f32le", "pipe:1",
    ]
    try:
        return subprocess.run(command, capture_output=True, check=True, timeout=180, creationflags=NO_WINDOW).stdout
    except subprocess.SubprocessError as exc:
        raise RuntimeError("Não foi possível preparar o áudio para transcrição.") from exc


def _captions_from_words(words, duration):
    groups = []
    group = []
    for word in words:
        phrase = "".join(item["text"] for item in group)
        if group and (
            word["start"] - group[-1]["end"] > 0.65
            or word["end"] - group[0]["start"] > 3.6
            or len(group) >= 7
            or len(phrase + word["text"]) > 48
            or (phrase.rstrip().endswith((".", "!", "?", "…")) and len(group) >= 3)
        ):
            groups.append(group)
            group = []
        group.append(word)
    if group:
        groups.append(group)

    cues = []
    for index, group in enumerate(groups):
        start = group[0]["start"]
        next_start = groups[index + 1][0]["start"] if index + 1 < len(groups) else duration
        end = round(min(next_start, duration, max(group[-1]["end"], start + 0.65)), 3)
        if end > start:
            cues.append({
                "id": uuid4().hex,
                "start": start,
                "end": end,
                "text": "".join(word["text"] for word in group).strip(),
                "words": group,
            })
    return cues


def transcribe(
    source: Path, clip: dict, metadata: dict, ffmpeg: str, model_dir: Path, progress: Progress,
) -> list[dict]:
    """Transcribe the selected audio track, with all returned times relative to the cut."""
    if not metadata.get("has_audio"):
        raise ValueError("Este vídeo não contém uma faixa de áudio.")
    start, end = float(clip["start"]), float(clip["end"])
    if not 0 <= start < end <= float(metadata["duration"]) + 0.001:
        raise ValueError("Os limites do corte precisam estar dentro do vídeo.")
    duration = end - start
    ffmpeg = ffmpeg_binary(ffmpeg)
    progress(1, "Carregando modelo local de legendas")
    model = _read_model(model_dir)

    # O FFmpeg fornece PCM diretamente e evita depender dos codecs do PyAV.
    import numpy as np

    words = []
    language = None
    for offset in range(0, math.ceil(duration), _WINDOW_SECONDS):
        window_end = min(duration, offset + _WINDOW_SECONDS)
        window_start = max(0, offset - _WINDOW_PADDING)
        window_duration = min(duration, window_end + _WINDOW_PADDING) - window_start
        progress(5 + 93 * offset / duration, "Transcrevendo áudio localmente")
        pcm = _extract_audio(source, ffmpeg, metadata, start + window_start, window_duration)
        if not pcm:
            continue
        audio = np.frombuffer(pcm, dtype="<f4")
        try:
            segments, info = model.transcribe(
                audio, language=language, word_timestamps=True, vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 400}, condition_on_previous_text=False,
                beam_size=3, best_of=3,
            )
            if info.language_probability >= 0.75 and info.duration_after_vad > 0:
                language = info.language
            for segment in segments:
                for word in segment.words or ():
                    word_start = max(0, word.start + window_start)
                    word_end = min(duration, word.end + window_start)
                    center = (word_start + word_end) / 2
                    text = word.word.replace("\r", " ").replace("\n", " ")
                    if offset <= center < window_end and text.strip():
                        if words and word_start < words[-1]["end"]:
                            if (word_end <= words[-1]["end"] + 0.04 or
                                    (text.strip() == words[-1]["text"].strip() and
                                     word_start < words[-1]["end"] - 0.1)):
                                continue
                            word_start = words[-1]["end"]
                        word_start, word_end = round(word_start, 3), round(word_end, 3)
                        if word_end > word_start:
                            words.append({"start": word_start, "end": word_end, "text": text})
                completed = min(window_end, segment.end + window_start)
                progress(5 + 93 * completed / duration, "Transcrevendo áudio localmente")
        except Exception as exc:
            raise RuntimeError("A transcrição local falhou. Verifique o modelo e o áudio selecionado.") from exc
    cues = _captions_from_words(words, duration)
    progress(100, "Legendas geradas" if cues else "Nenhuma fala identificada neste corte")
    return cues
