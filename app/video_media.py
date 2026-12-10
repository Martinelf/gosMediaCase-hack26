"""Local FFmpeg scene detection and bounded, time-covered frame sampling."""
import asyncio
import io
import json
import math
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

from .config import Settings
from .images import PreparedImage
from .logging_config import logger
from .providers import ProviderError


@dataclass
class VideoInfo:
    duration: float
    width: int
    height: int
    stream_index: int
    has_audio: bool = False
    audio_offset: float = 0.0


@dataclass
class Frame:
    time: float
    path: Path


@dataclass
class Interval:
    start: float
    end: float
    frames: list[Frame]


def timecode(seconds: float) -> str:
    if 0 < seconds < 1:
        return f'00:00.{int(seconds * 1000):03d}'
    value = max(0, int(seconds + 0.5))
    return f'{value // 60:02d}:{value % 60:02d}'


def plan_intervals(duration: float, cuts: list[float], target: float) -> list[tuple[float, float]]:
    intervals, start = [], 0.0
    while duration - start > target * 1.5:
        candidates = [x for x in cuts if start + target * .5 <= x <= start + target * 1.5]
        end = min(candidates, key=lambda x: abs(x - start - target)) if candidates else start + target
        intervals.append((start, end))
        start = end
    intervals.append((start, duration))
    return intervals


def sample_times(start, end, cuts, settings):
    margin = min(.35, (end - start) / 4)
    baseline = [start + margin]
    t = start + settings.video_sample_seconds
    while t < end - margin:
        baseline.append(t)
        t += settings.video_sample_seconds
    if end - margin - baseline[-1] >= .2:
        baseline.append(end - margin)
    limit = settings.video_frames_per_segment
    if len(baseline) > limit:
        baseline = [baseline[round(i * (len(baseline)-1)/(limit-1))] for i in range(limit)]
    extras = []
    for cut in cuts:
        candidate = min(cut + margin, end - margin)
        if start < cut < end and all(abs(candidate-x) >= .2 for x in baseline + extras):
            extras.append(candidate)
    available = limit - len(baseline)
    if len(extras) > available:
        extras = [extras[round((i+.5)*len(extras)/available-.5)] for i in range(available)] if available else []
    return sorted(round(x, 4) for x in baseline + extras)


def media_ready(settings: Settings):
    return bool(shutil.which(settings.ffmpeg_path) and shutil.which(settings.ffprobe_path))


async def command(executable: str, args: list[str], timeout: float):
    started = time.monotonic()
    name = 'ffprobe' if 'ffprobe' in Path(executable).name.lower() else 'ffmpeg'
    flags = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}
    try:
        process = await asyncio.create_subprocess_exec(executable, *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **flags)
    except FileNotFoundError as exc:
        raise ProviderError('video_tools_missing', 'Для видео установите FFmpeg и ffprobe и добавьте их в PATH.', 503) from exc
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError):
        if process.returncode is None:
            process.kill()
        await process.communicate()
        raise
    details = {'tool': name, 'exit_code': process.returncode,
               'duration_ms': int((time.monotonic()-started)*1000), 'stderr_bytes': len(stderr)}
    logger.debug('video.media_command', extra={'fields': details})
    if process.returncode:
        raise ProviderError('video_decode_failed', 'FFmpeg не смог прочитать видеоряд. Проверьте файл и кодек.',
                            422, details=details)
    return stdout.decode('utf-8', errors='replace'), stderr.decode('utf-8', errors='replace')


def input_args(path):
    return ['-protocol_whitelist', 'file,pipe', '-format_whitelist', 'mov,matroska,webm,wav,mp3,ogg,flac,aac', '-i', str(path)]


async def probe(path: Path, settings: Settings) -> VideoInfo:
    stdout, _ = await command(settings.ffprobe_path, ['-v', 'error', *input_args(path),
        '-show_entries', 'format=duration,format_name,start_time:stream=index,codec_type,width,height,duration,avg_frame_rate,start_time:stream_disposition=attached_pic',
        '-of', 'json'], settings.video_media_timeout_seconds)
    try:
        raw = json.loads(stdout)
        streams = [s for s in raw['streams'] if s.get('codec_type') == 'video' and
                   not s.get('disposition', {}).get('attached_pic')]
        stream = streams[0]
        values = [float(x) for x in (stream.get('duration'), raw.get('format', {}).get('duration'))
                  if x not in (None, '', 'N/A')]
        duration = float(stream['duration']) if stream.get('duration') not in (None, '', 'N/A') else max(values)
        width, height = int(stream['width']), int(stream['height'])
        if not math.isfinite(duration) or duration <= 0 or width <= 0 or height <= 0:
            raise ValueError()
        if max(values) > settings.video_max_duration_seconds + .01:
            raise ProviderError('video_too_long', f'Видео должно быть не длиннее {settings.video_max_duration_seconds:g} секунд.', 422)
        if width * height > 7680 * 4320:
            raise ProviderError('video_resolution_limit', 'Разрешение видео превышает 8K.', 422)
        audio = next((s for s in raw['streams'] if s.get('codec_type') == 'audio'), None)
        return VideoInfo(duration, width, height, int(stream['index']), has_audio=audio is not None,
                         audio_offset=audio_offset(audio, raw.get('format', {})))
    except ProviderError:
        raise
    except (ValueError, KeyError, TypeError, IndexError, ZeroDivisionError) as exc:
        raise ProviderError('invalid_video', 'Не найден видеоряд с корректной длительностью. Поддерживаются MP4, MOV, WEBM и MKV.', 422) from exc


def audio_offset(audio: dict | None, container: dict) -> float:
    """Сдвиг начала аудиодорожки относительно начала файла, в секундах.

    FFmpeg пишет извлечённый WAV от первого сэмпла, поэтому таймкоды расшифровки
    нужно вернуть на место, чтобы они совпадали с таймкодами интервалов.
    """
    if not audio:
        return 0.0
    try:
        value = float(audio.get('start_time', 0)) - float(container.get('start_time', 0))
    except (TypeError, ValueError):
        return 0.0
    return value if math.isfinite(value) and value > 0 else 0.0


async def extract_audio(path: Path, target: Path, settings: Settings) -> Path:
    """Извлечь первую аудиодорожку в WAV 16 кГц моно — формат входа GigaAM."""
    await command(settings.ffmpeg_path, ['-hide_banner', '-nostdin', '-v', 'error', *input_args(path),
        '-map', '0:a:0', '-vn', '-sn', '-dn', '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', '-y', str(target)],
        settings.video_media_timeout_seconds)
    return target


async def prepare_video(path: Path, directory: Path, settings: Settings):
    info = await probe(path, settings)
    scan_edge = min(320, max(info.width, info.height))
    frame_edge = min(settings.video_frame_edge, max(info.width, info.height))
    prefix = ['-hide_banner', '-nostdin', '-threads', '2', '-filter_threads', '1', *input_args(path),
              '-map', f'0:{info.stream_index}', '-an', '-sn', '-dn', '-t', str(info.duration)]
    stdout, _ = await command(settings.ffmpeg_path, ['-v', 'error', *prefix,
        '-vf', f'setpts=PTS-STARTPTS,scale={scan_edge}:{scan_edge}:force_original_aspect_ratio=decrease,scdet=threshold={settings.video_scene_threshold},metadata=mode=print:key=lavfi.scd.time:file=-',
        '-f', 'null', '-'], settings.video_media_timeout_seconds)
    cuts = []
    for value in re.findall(r'lavfi\.scd\.time=([0-9.]+)', stdout):
        moment = float(value)
        if 0 < moment < info.duration and (not cuts or moment - cuts[-1] >= 1):
            cuts.append(moment)
    plans = plan_intervals(info.duration, cuts, settings.video_segment_seconds)
    requested = sorted({t for start, end in plans for t in sample_times(start, end, cuts, settings)})
    expression = 'gt(' + '+'.join(fr'gte(t\,{t:.4f})' for t in requested) + r'\,selected_n)'
    _, stderr = await command(settings.ffmpeg_path, ['-v', 'info', *prefix,
        '-vf', f"setpts=PTS-STARTPTS,select='{expression}',scale={frame_edge}:{frame_edge}:force_original_aspect_ratio=decrease,showinfo",
        '-fps_mode', 'vfr', '-q:v', '3', '-threads', '1', '-frames:v', str(len(requested)),
        str(directory / 'frame-%05d.jpg')], settings.video_media_timeout_seconds)
    actual = [float(x) for x in re.findall(r'\bn:\s*\d+.*?pts_time:([0-9.eE+\-]+)', stderr)]
    paths = sorted(directory.glob('frame-*.jpg'))
    if not paths or len(paths) != len(actual):
        raise ProviderError('video_frames_missing', 'Не удалось извлечь кадры видеоряда.', 422)
    frames = [Frame(round(t, 4), p) for t, p in zip(actual, paths)]
    intervals = []
    for start, end in plans:
        selected = [f for f in frames if start <= f.time < end]
        if not selected:
            # Very short/VFR intervals still get the nearest real frame, marked by its actual time.
            selected = [min(frames, key=lambda f: abs(f.time - (start+end)/2))]
        intervals.append(Interval(start, end, await asyncio.to_thread(deduplicate, selected)))
    logger.info('video.prepared', extra={'fields': {'duration_seconds': info.duration,
        'width': info.width, 'height': info.height, 'scene_changes': len(cuts),
        'intervals': len(intervals), 'extracted_frames': len(frames),
        'selected_frames': sum(len(x.frames) for x in intervals)}})
    return info, cuts, intervals


def deduplicate(frames: list[Frame]) -> list[Frame]:
    kept, previous = [], None
    for i, frame in enumerate(frames):
        with Image.open(frame.path) as image:
            thumb = image.convert('RGB').resize((48, 48))
        delta = 255 if previous is None else sum(ImageStat.Stat(ImageChops.difference(thumb, previous)).mean) / 3
        if delta > 1.5 or i in (0, len(frames)-1):
            kept.append(frame)
            previous = thumb
    return kept


def load_frame(frame: Frame) -> PreparedImage:
    data = frame.path.read_bytes()
    with Image.open(io.BytesIO(data)) as image:
        return PreparedImage(data, 'image/jpeg', image.width, image.height)
