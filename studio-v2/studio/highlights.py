"""Rank gameplay moments from locally decoded motion and audio activity."""

import math
import statistics
import subprocess
import tempfile
import uuid
from collections.abc import Iterator
from io import SEEK_END
from pathlib import Path

from .media import INPUT_OPTIONS, NO_WINDOW, Progress, audio_map, video_map


SAMPLES_PER_SECOND = 4
FRAME_WIDTH = 96
FRAME_HEIGHT = 54
AUDIO_RATE = 8000
MAX_SUGGESTIONS = 12

# Exclude the HUD-heavy outer edges and retain a grid of independently moving areas.
TILES = tuple(
    tuple(y * FRAME_WIDTH + x for y in range(top, top + 10, 2) for x in range(left, left + 12, 2))
    for top in range(6, 46, 10)
    for left in range(12, 84, 12)
)


def _blocks(ffmpeg: str, source: Path, duration: float, filters: list[str], size: int) -> Iterator[bytes]:
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-threads", "2",
               "-filter_threads", "1", *INPUT_OPTIONS, "-i", str(source.resolve()),
               *filters, "-t", str(duration), "pipe:1"]
    # A failed or damaged input can emit more diagnostics than a pipe can hold.
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=errors, creationflags=NO_WINDOW,
    ) as process:
        try:
            while block := process.stdout.read(size):
                yield block
            if process.wait():
                errors.seek(0, SEEK_END)
                errors.seek(max(0, errors.tell() - 2048))
                detail = errors.read().decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"O FFmpeg não conseguiu analisar o vídeo. {detail}".strip())
        finally:
            if process.poll() is None:
                process.kill()


def _quantile(ordered: list[float], fraction: float) -> float:
    index = (len(ordered) - 1) * fraction
    lower = int(index)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (index - lower)


def _motion(previous: bytes, current: bytes) -> float:
    # A flash/fade shifts the entire frame's brightness, unlike moving objects.
    brightness_shift = (sum(current) - sum(previous)) / len(current)
    activity = sorted(
        sum(abs(current[index] - previous[index] - brightness_shift) for index in tile) / len(tile)
        for tile in TILES
    )
    return 0.72 * statistics.fmean(activity) + 0.28 * _quantile(activity, 0.80)


def _video_activity(source: Path, metadata: dict, seconds: float, ffmpeg: str, progress: Progress) -> list[float]:
    filters = ["-map", video_map(metadata), "-an", "-sn", "-dn", "-vf",
               f"fps={SAMPLES_PER_SECOND}:start_time=0,scale={FRAME_WIDTH}:{FRAME_HEIGHT}:flags=area,format=gray",
               "-threads", "1", "-c:v", "rawvideo", "-f", "rawvideo"]
    previous = None
    motion = []
    size = FRAME_WIDTH * FRAME_HEIGHT
    for frame in _blocks(ffmpeg, source, seconds, filters, size):
        if len(frame) != size:
            break
        motion.append(_motion(previous, frame) if previous is not None else 0.0)
        previous = frame
        if len(motion) % (SAMPLES_PER_SECOND * 3) == 0:
            progress(min(69, 70 * len(motion) / (seconds * SAMPLES_PER_SECOND)), "Medindo movimento da gameplay")
    return motion


def _audio_activity(source: Path, metadata: dict, seconds: float, ffmpeg: str, progress: Progress) -> list[float]:
    filters = ["-map", audio_map(metadata), "-vn", "-sn", "-dn", "-af",
               f"aresample={AUDIO_RATE}:async=1:first_pts=0", "-ac", "1", "-f", "s16le"]
    levels = []
    for block in _blocks(ffmpeg, source, seconds, filters, 2 * AUDIO_RATE // SAMPLES_PER_SECOND):
        samples = memoryview(block[:len(block) - len(block) % 2]).cast("h")
        if not samples:
            break
        mean_square = sum(sample * sample for sample in samples) / len(samples)
        levels.append(10 * math.log10(max(mean_square, 1) / (32768 * 32768)))
        if len(levels) % (SAMPLES_PER_SECOND * 5) == 0:
            progress(min(94, 70 + 25 * len(levels) / (seconds * SAMPLES_PER_SECOND)), "Medindo variações do áudio")
    return levels


def _average(values: list[float], radius: int) -> list[float]:
    return [statistics.fmean(values[max(0, i - radius):i + radius + 1]) for i in range(len(values))]


def _evidence(motion: list[float], audio: list[float]) -> tuple[list[float], list[float], list[float], float]:
    # A single frame change, such as a loading screen, cannot dominate a peak.
    sustained_motion = [statistics.median(motion[max(0, i - 2):i + 3]) for i in range(len(motion))]
    distribution = sorted(sustained_motion)
    motion_base = _quantile(distribution, 0.44)
    motion_scale = max(3.5, _quantile(distribution, 0.90) - motion_base)
    motion_floor = max(3.4, min(8.0, motion_base + 1.7))
    aligned_audio = audio[:len(motion)] + [-90.0] * max(0, len(motion) - len(audio))
    audio_distribution = sorted(aligned_audio)
    audio_base = max(-43.0, _quantile(audio_distribution, 0.48))
    audio_scale = max(8.0, _quantile(audio_distribution, 0.88) - _quantile(audio_distribution, 0.32))
    smoothed_audio = _average(aligned_audio, 1)
    sound = []
    for i, loudness in enumerate(smoothed_audio):
        recent = smoothed_audio[max(0, i - 12):max(0, i - 3)]
        onset = max(0.0, loudness - statistics.median(recent) - 5) if recent and loudness > -36 else 0.0
        level = max(0.0, (loudness - audio_base) / audio_scale)
        sound.append(min(2.2, 0.76 * level + 0.24 * min(3.0, onset / 10)))

    strength = []
    for movement, sound_change in zip(sustained_motion, sound):
        relative = min(3.0, max(0.0, (movement - motion_base) / motion_scale))
        absolute = min(2.0, max(0.0, (movement - motion_floor) / 10))
        visual_gate = min(1.0, movement / (1.6 * motion_floor))
        strength.append(0.76 * relative + 0.44 * absolute + 0.62 * sound_change * visual_gate)
    return _average(strength, 2), sustained_motion, sound, motion_floor


def _context(evidence: list[float], peak: int, baseline: float, duration: float) -> tuple[float, float]:
    fps = SAMPLES_PER_SECOND
    threshold = min(evidence[peak] * 0.60, max(0.24, baseline + 0.18))

    def quiet_edge(direction: int, limit: int) -> int:
        consecutive = 0
        for offset in range(1, limit * fps + 1):
            index = peak + offset * direction
            if not 0 <= index < len(evidence):
                return index
            consecutive = consecutive + 1 if evidence[index] <= threshold else 0
            if consecutive >= fps:
                return index
        return peak + limit * fps * direction

    # Keep lead-in and aftermath even for a sudden impact, and extend through nearby activity.
    start = max(0.0, min(quiet_edge(-1, 14) / fps, peak / fps - 4.5))
    end = min(duration, max(quiet_edge(1, 15) / fps, peak / fps + 4.0))
    minimum = min(8.5, duration)
    start = max(0.0, min(start, end - minimum))
    end = min(duration, max(end, start + minimum))
    return round(start, 3), round(end, 3)


def _select(motion: list[float], audio: list[float], duration: float) -> list[dict]:
    if len(motion) < 3 or duration < 1.5:
        return []
    evidence, movement, sound, motion_floor = _evidence(motion, audio)
    distribution = sorted(evidence)
    baseline = _quantile(distribution, 0.50)
    threshold = max(0.82, _quantile(distribution, 0.74) + 0.12)
    fps = SAMPLES_PER_SECOND
    candidates = []
    for index in range(1, len(evidence) - 1):
        value = evidence[index]
        if value < threshold or value <= evidence[index - 1] or value < evidence[index + 1]:
            continue
        if not 0.5 <= index / fps <= duration - 0.5:
            continue
        if movement[index] < motion_floor and (movement[index] < 0.75 * motion_floor or sound[index] < 0.7):
            continue
        nearby = evidence[max(0, index - 9 * fps):max(0, index - 3 * fps)] + evidence[index + 3 * fps:index + 9 * fps]
        reference = statistics.median(nearby) if nearby else baseline
        prominence = value - reference
        if prominence >= 0.22:
            candidates.append((value + 0.35 * prominence, index))

    selected = []
    for quality, index in sorted(candidates, reverse=True):
        peak = index / fps
        start, end = _context(evidence, index, baseline, duration)
        duplicate = any(
            abs(peak - clip["peak"]) < 9.0
            or min(end, clip["end"]) - max(start, clip["start"]) > 0.30 * min(end - start, clip["end"] - clip["start"])
            for clip in selected
        )
        if duplicate:
            continue
        with_sound = max(sound[max(0, index - 2):index + 3]) >= 0.45
        reason = "Movimento sustentado com aumento de intensidade no áudio" if with_sound else "Movimento sustentado acima do padrão da gravação"
        selected.append({
            "id": uuid.uuid4().hex,
            "title": f"Momento {len(selected) + 1}",
            "start": start,
            "end": end,
            "peak": peak,
            "beats": {"setup": start, "climax": peak, "resolution": end},
            "score": min(99, round(50 + 24 * math.log1p(quality))),
            "reason": reason,
            "pan": 0.5,
            "captions": [],
        })
        if len(selected) == MAX_SUGGESTIONS:
            break
    return selected


def analyze(source: Path, metadata: dict, ffmpeg: str, progress: Progress) -> list[dict]:
    """Read one media file locally and return the strongest distinct suggestions first."""
    duration = float(metadata["duration"])
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("O vídeo precisa ter uma duração válida para a análise.")
    progress(0, "Iniciando análise local")
    motion = _video_activity(source, metadata, duration, ffmpeg, progress)
    if not motion:
        raise RuntimeError("Nenhum quadro de vídeo foi encontrado para análise.")
    progress(70, "Medindo variações do áudio" if metadata.get("has_audio") else "Avaliando o movimento")
    audio = _audio_activity(source, metadata, duration, ffmpeg, progress) if metadata.get("has_audio") else []
    progress(95, "Localizando o começo, o pico e o desfecho")
    suggestions = _select(motion, audio, duration)
    progress(100, "Análise local concluída")
    return suggestions
