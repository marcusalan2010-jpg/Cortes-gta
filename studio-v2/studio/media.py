"""Metadata, browser proxies and vertical MP4 rendering through FFmpeg."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from fractions import Fraction
from threading import Timer
from typing import Callable
from uuid import uuid4


Progress = Callable[[float, str], None]
_INPUT_FORMATS = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mpegts,avi,flv,mpeg,mxf,ogg,asf,nut"
INPUT_OPTIONS = ["-protocol_whitelist", "file,pipe", "-format_whitelist", _INPUT_FORMATS]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_ASS_ESCAPES = str.maketrans({"\\": "\\\u200b", "{": r"\{", "}": r"\}", "\r": "", "\n": r"\N"})


def _number(value, default=0.0):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def _ratio(value):
    try:
        return float(Fraction(str(value).replace(":", "/")))
    except (ZeroDivisionError, ValueError, OverflowError):
        return 0.0


def _video_stream(stream):
    return stream.get("codec_type") == "video" and not stream.get("disposition", {}).get("attached_pic")


def _packet_timing(source, ffprobe, video_index, origin, fps):
    """Recover duration from video packets when the container has no seek index."""
    command = [ffprobe, "-v", "error", *INPUT_OPTIONS, "-select_streams", str(video_index), "-show_packets",
               "-show_entries", "packet=pts_time,dts_time,duration_time", "-of", "compact=p=0", str(source.resolve())]
    first = last = final = None
    count = 0
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          stdin=subprocess.DEVNULL, creationflags=NO_WINDOW) as process:
        timeout = Timer(240, process.kill)
        timeout.daemon = True
        timeout.start()
        try:
            for line in process.stdout:
                values = dict(field.split(b"=", 1) for field in line.split(b"|") if b"=" in field)
                timestamp = _number(values.get(b"pts_time"), None)
                if timestamp is None:
                    timestamp = _number(values.get(b"dts_time"), None)
                if timestamp is None:
                    continue
                end = timestamp + max(0.0, _number(values.get(b"duration_time")))
                first = timestamp if first is None else min(first, timestamp)
                last = timestamp if last is None else max(last, timestamp)
                final = end if final is None else max(final, end)
                count += 1
            if process.wait() or first is None:
                return 0.0, fps
        finally:
            timeout.cancel()
            if process.poll() is None:
                process.kill()
                process.wait()
    interval = (last - first) / (count - 1) if count > 1 and last > first else 1.0 / fps
    if final <= last:
        final = last + interval
    return final - (first if origin is None else origin), 1 / interval


def probe(source: Path, ffprobe: str) -> dict:
    """Return the chosen video and preferably default audio, plus display dimensions."""
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", *INPUT_OPTIONS, "-show_format", "-show_streams",
             "-of", "json", str(source.resolve())],
            capture_output=True, check=True, timeout=30, creationflags=NO_WINDOW,
        )
        data = json.loads(result.stdout)
    except FileNotFoundError as exc:
        raise RuntimeError("FFprobe não está disponível. Verifique a instalação do FFmpeg.") from exc
    except (subprocess.SubprocessError, ValueError) as exc:
        raise ValueError("O FFprobe não conseguiu ler este arquivo de vídeo.") from exc

    streams = data.get("streams", [])
    video = next((stream for stream in streams if _video_stream(stream)), None)
    if not video or not video.get("width") or not video.get("height"):
        raise ValueError("O arquivo precisa conter uma faixa de vídeo.")
    container = data.get("format", {})
    fps = _ratio(video.get("avg_frame_rate")) or _ratio(video.get("r_frame_rate")) or 30.0
    origin = _number(container.get("start_time"), None)
    duration = _number(video.get("duration"))
    if duration > 0 and origin is not None:
        duration += max(0.0, _number(video.get("start_time"), origin) - origin)
    duration = duration or _number(container.get("duration"))
    if duration <= 0:
        duration, fps = _packet_timing(source, ffprobe, video["index"], origin, fps)
    if duration <= 0:
        raise ValueError("O vídeo precisa ter uma duração válida.")

    audio_streams = [stream for stream in streams if stream.get("codec_type") == "audio"]
    audio = next((stream for stream in audio_streams if stream.get("disposition", {}).get("default")), None)
    audio = audio or next(iter(audio_streams), None)
    rotation = next(
        (side["rotation"] for side in video.get("side_data_list", []) if "rotation" in side),
        video.get("tags", {}).get("rotate", 0),
    )
    sar = _ratio(video.get("sample_aspect_ratio")) or 1.0
    width = max(1, round(video["width"] * sar))
    height = video["height"]
    if round(_number(rotation)) % 180 == 90:
        width, height = height, width
    return {
        "duration": duration,
        "width": width,
        "height": height,
        "has_audio": audio is not None,
        "fps": fps,
        "video_index": video["index"],
        "audio_index": audio["index"] if audio else None,
        "audio_channels": audio.get("channels", 2) if audio else 0,
        "audio_sample_rate": round(_number(audio.get("sample_rate"), 48000)) if audio else 0,
        "sar": sar,
        "rotation": _number(rotation),
        "color_space": video.get("color_space"),
        "color_primaries": video.get("color_primaries"),
        "color_transfer": video.get("color_transfer"),
        "color_range": video.get("color_range"),
    }


def ffmpeg_binary(ffmpeg: str) -> str:
    found = shutil.which(ffmpeg)
    if not found:
        raise RuntimeError("FFmpeg não está disponível. Verifique a instalação.")
    return str(Path(found).resolve())


def audio_map(metadata):
    index = metadata.get("audio_index")
    return f"0:{index}" if index is not None else "0:a:0"


def video_map(metadata):
    index = metadata.get("video_index")
    return f"0:{index}" if index is not None else "0:V:0"


def _common(ffmpeg):
    return [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-filter_threads", "2"]


def _encode(command, working_dir, duration, progress, label):
    command.extend(["-stats_period", "0.35", "-progress", "pipe:1", "-nostats"])
    with tempfile.TemporaryFile() as errors:
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors, cwd=working_dir,
                              stdin=subprocess.DEVNULL, creationflags=NO_WINDOW) as process:
            try:
                reported = -1.0
                for line in process.stdout:
                    if line.startswith(b"out_time_us="):
                        elapsed = _number(line.partition(b"=")[2]) / 1_000_000
                        percent = min(99.0, max(0.0, 100.0 * elapsed / duration))
                        if percent > reported:
                            progress(percent, label)
                            reported = percent
                code = process.wait()
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
        if code:
            errors.seek(max(0, errors.tell() - 3000))
            message = errors.read().decode("utf-8", errors="replace").strip()
            raise RuntimeError(message or f"FFmpeg encerrou com código {code}.")


def _geometry_filters(metadata):
    filters = []
    if abs(_number(metadata.get("sar"), 1) - 1) > 0.001:
        filters.extend([r"scale=w=max(2\,trunc(iw*sar/2)*2):h=ih", "setsar=1"])
    return filters


def _finish_filters(filters, metadata):
    transfer = metadata.get("color_transfer")
    if transfer in {"smpte2084", "arib-std-b67"}:
        inputs = ""
        if not metadata.get("color_primaries") or metadata["color_primaries"] == "unknown":
            inputs += ":pin=bt2020"
        if not metadata.get("color_space") or metadata["color_space"] == "unknown":
            inputs += ":min=bt2020nc"
        filters.extend([f"zscale=t=linear:npl=100{inputs}", "format=gbrpf32le", "zscale=p=bt709",
                        "tonemap=tonemap=mobius:desat=1", "zscale=t=bt709:m=bt709:r=tv"])
    filters.extend(["setsar=1", "format=yuv420p"])


def _color_output(metadata):
    if metadata.get("color_transfer") in {"smpte2084", "arib-std-b67"}:
        return ["-colorspace", "bt709", "-color_primaries", "bt709",
                "-color_trc", "bt709", "-color_range", "tv"]
    # FFmpeg propagates the source SDR color tags/range through the scale filters.
    return []


def _audio_output(metadata, preview):
    if not metadata.get("has_audio"):
        return ["-an"]
    channels = min(2 if preview else 6, max(1, int(metadata.get("audio_channels") or 2)))
    bitrate = "128k" if preview else {1: "160k", 2: "256k"}.get(channels, "384k")
    sample_rate = metadata.get("audio_sample_rate", 48000)
    if sample_rate not in {32000, 44100, 48000, 88200, 96000} or preview:
        sample_rate = 48000
    return ["-map", audio_map(metadata), "-c:a", "aac", "-b:a", bitrate, "-ar", str(sample_rate),
            "-ac", str(channels)]


def _timecode(value):
    hours, rest = divmod(value, 360000)
    minutes, rest = divmod(rest, 6000)
    seconds, fraction = divmod(rest, 100)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{fraction:02d}"


def _ass_text(text):
    return text.translate(_ASS_ESCAPES)


def _cue_dialogues(cue, duration):
    text = str(cue.get("text", "")).strip()
    start = min(duration, max(0, _number(cue.get("start"))))
    end = min(duration, max(0, _number(cue.get("end"))))
    start_cs, end_cs = round(start * 100), round(end * 100)
    if not text or end_cs <= start_cs:
        return

    words = cue.get("words") or []
    tokens = [str(word.get("text", "")) for word in words]
    if " ".join("".join(tokens).split()) != " ".join(text.split()):
        if " ".join(" ".join(tokens).split()) != " ".join(text.split()):
            words = []
        else:
            tokens = [tokens[0], *(" " + word.lstrip() for word in tokens[1:])]
    if not words:
        yield start_cs, end_cs, _ass_text(text)
        return

    cursor = start_cs
    for index, word in enumerate(words):
        word_start = min(end_cs, max(cursor, round(_number(word.get("start"), start) * 100)))
        word_end = min(end_cs, max(word_start, round(_number(word.get("end"), end) * 100)))
        if cursor < word_start:
            yield cursor, word_start, _ass_text(text)
        if word_start < word_end:
            before = _ass_text("".join(tokens[:index]).lstrip())
            token = _ass_text(tokens[index].lstrip() if index == 0 else tokens[index])
            after = _ass_text("".join(tokens[index + 1:]).rstrip())
            yield word_start, word_end, before + r"{\1c&H55DFFF&}" + token + r"{\r}" + after
        cursor = word_end
    if cursor < end_cs:
        yield cursor, end_cs, _ass_text(text)


def _write_ass(path, captions, duration):
    lines = []
    for cue in captions:
        for start, end, text in _cue_dialogues(cue, duration):
            lines.append(f"Dialogue: 0,{_timecode(start)},{_timecode(end)},Default,,0,0,0,,{text}")
    if not lines:
        return False
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,70,&H00FFFFFF,&H00FFFFFF,&H00000000,&H40000000,-1,0,0,0,100,100,0,0,1,6,2,2,88,88,323,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    path.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")
    return True


_X264_QUALITY = ["-c:v", "libx264", "-preset", "fast", "-crf", "17", "-threads:v", "4"]
_X264_PREVIEW = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-threads:v", "4"]
_NVENC_QUALITY = ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-rc", "vbr", "-cq", "19",
                  "-b:v", "0", "-spatial_aq", "1", "-rc-lookahead", "12"]


def render(
    source: Path, clip: dict, destination: Path, metadata: dict, ffmpeg: str, *,
    preview: bool, progress: Progress, allow_nvenc: bool = True,
) -> str:
    """Render the same crop and captions for both preview and delivery."""
    start, end = _number(clip.get("start"), -1), _number(clip.get("end"), -1)
    if not 0 <= start < end <= float(metadata["duration"]) + 0.001:
        raise ValueError("Os limites do corte precisam estar dentro do vídeo.")
    duration = end - start
    pan = min(1.0, max(0.0, _number(clip.get("pan"), 0.5)))
    width, height = (360, 640) if preview else (1080, 1920)
    label = "Renderizando prévia" if preview else "Exportando MP4"
    ffmpeg = ffmpeg_binary(ffmpeg)
    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(f".{destination.stem}-{uuid4().hex}.mp4")

    try:
        with tempfile.TemporaryDirectory(prefix="gta-legendas-") as folder:
            filters = _geometry_filters(metadata)
            filters.extend([
                rf"crop=w=min(iw\,ih*9/16):h=min(ih\,iw*16/9):x=(iw-ow)*{pan:.6f}:y=(ih-oh)/2",
                f"scale={width}:{height}:flags={'bicubic' if preview else 'lanczos'}",
            ])
            _finish_filters(filters, metadata)
            source_rate = max(1.0, _number(metadata.get("fps"), 30))
            if preview:
                filters.append(f"fps={min(30.0, source_rate):.6f}")
            elif source_rate > 60:
                filters.append("fps=60")
            if _write_ass(Path(folder) / "captions.ass", clip.get("captions") or [], duration):
                filters.append("ass=captions.ass")

            base = [*_common(ffmpeg), "-ss", f"{start:.6f}", "-threads", "4", *INPUT_OPTIONS, "-i",
                    str(source.resolve()), "-t", f"{duration:.6f}", "-map", video_map(metadata),
                    *_audio_output(metadata, preview), "-vf", ",".join(filters), "-map_metadata", "-1",
                    "-map_chapters", "-1", "-sn", "-dn", "-movflags", "+faststart", *_color_output(metadata)]
            if not preview and source_rate <= 60:
                base.extend(["-fps_mode:v", "vfr", "-enc_time_base:v", "-1"])
            candidates = [_X264_PREVIEW] if preview else [_X264_QUALITY]
            if not preview and allow_nvenc:
                candidates.insert(0, _NVENC_QUALITY)
            for settings in candidates:
                encoder = settings[1]
                try:
                    _encode([*base, *settings, str(partial)], folder, duration, progress, label)
                except RuntimeError as exc:
                    partial.unlink(missing_ok=True)
                    if encoder != "h264_nvenc":
                        raise RuntimeError(f"Falha ao gerar MP4 com FFmpeg. {exc}") from exc
                    progress(0, "Aceleração NVIDIA indisponível. Continuando com a CPU.")
                else:
                    if not partial.is_file() or not partial.stat().st_size:
                        raise RuntimeError("O FFmpeg gerou um arquivo vazio.")
                    os.replace(partial, destination)
                    progress(100, label)
                    return encoder
    finally:
        partial.unlink(missing_ok=True)


def build_proxy(source: Path, destination: Path, metadata: dict, ffmpeg: str, progress: Progress):
    """Create a low-resolution file that browsers can seek without decoding the original."""
    ffmpeg = ffmpeg_binary(ffmpeg)
    destination = destination.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(f".{destination.stem}-{uuid4().hex}.mp4")
    filters = _geometry_filters(metadata)
    filters.append(
        r"scale=w=min(960\,iw):h=min(540\,ih):force_original_aspect_ratio=decrease:force_divisible_by=2"
    )
    _finish_filters(filters, metadata)
    filters.append(f"fps={min(30.0, max(1.0, _number(metadata.get('fps'), 30))):.6f}")
    command = [*_common(ffmpeg), "-threads", "4", *INPUT_OPTIONS, "-i", str(source.resolve()),
               "-map", video_map(metadata), *_audio_output(metadata, True), "-vf", ",".join(filters),
               "-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn", "-movflags", "+faststart",
               *_color_output(metadata), *_X264_PREVIEW, "-g", "30", str(partial)]
    try:
        _encode(command, None, metadata["duration"], progress, "Preparando vídeo para reprodução")
        if not partial.is_file() or not partial.stat().st_size:
            raise RuntimeError("O FFmpeg gerou um arquivo vazio.")
        os.replace(partial, destination)
        progress(100, "Vídeo pronto para reprodução")
    except RuntimeError as exc:
        raise RuntimeError(f"Falha ao preparar o vídeo para reprodução. {exc}") from exc
    finally:
        partial.unlink(missing_ok=True)
