from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from importlib.metadata import version
import json
import math
import threading
import wave
from pydantic import ValidationError
from ..config import Settings
from ..schemas.contract import Segment
from ..utils.files import JsonCache, ProcessingError, file_hash, run_process


@dataclass
class MediaInfo:
    duration_sec: float
    sha256: str
    streams: list[dict]
    audio_start_sec: float = 0.0


def probe(path: Path, settings: Settings) -> MediaInfo:
    try:
        data = json.loads(run_process([settings.ffprobe, '-v', 'error', '-show_format', '-show_streams',
                                       '-of', 'json', str(path)], settings.process_timeout))
        duration = float(data['format']['duration'])
        if not math.isfinite(duration) or duration <= 0 or duration > settings.max_media_sec:
            raise ValueError('duration')
        streams = [{key: stream[key] for key in ('index', 'codec_type', 'codec_name', 'sample_rate',
                    'channels', 'width', 'height', 'start_time', 'duration') if key in stream}
                   for stream in data.get('streams', [])]
        audio = next((s for s in streams if s.get('codec_type') == 'audio'), None)
        offset = max(0.0, float(audio.get('start_time', 0)) - float(data['format'].get('start_time', 0))) if audio else 0
        if not math.isfinite(offset):
            raise ValueError('offset')
        return MediaInfo(duration_sec=duration, sha256=file_hash(path), streams=streams, audio_start_sec=offset)
    except (ValueError, KeyError, TypeError) as exc:
        raise ProcessingError('Не удалось определить допустимую длительность медиа.') from exc


class GigaAMTranscriber:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.model = None
        self.error = ''
        self.lock = threading.RLock()
        self.cache = JsonCache(settings.cache_root / 'asr')
        self.package_version = 'unavailable'

    def load(self):
        if not self.settings.asr_enabled:
            self.error = 'Распознавание речи отключено (AI_ASR_ENABLED=false).'
            return
        with self.lock:
            if self.model is not None:
                return
            try:
                import gigaam
                self.package_version = version('gigaam')
                self.model = gigaam.load_model(self.settings.asr_model, device=self.settings.asr_device,
                                               fp16_encoder=False)
                self.model.eval()
                self.error = ''
            except Exception:
                self.error = 'Не удалось загрузить GigaAM. Проверьте requirements-asr.txt, веса и совместимость torch/torchaudio.'

    @staticmethod
    def result_text(result) -> str:
        if isinstance(result, dict) and 'e2e' in result:
            result = result['e2e']
        if isinstance(result, str):
            return result.strip()
        if hasattr(result, 'text'):
            return result.text.strip()
        if isinstance(result, dict) and isinstance(result.get('text'), str):
            return result['text'].strip()
        raise ProcessingError('Неподдерживаемый ответ версии GigaAM.')

    def transcribe(self, path: Path, info: MediaInfo) -> tuple[list[Segment], bool]:
        if not any(s.get('codec_type') == 'audio' for s in info.streams):
            raise ProcessingError('В файле отсутствует аудиодорожка; содержимое требует ручной проверки.')
        if self.model is None:
            raise ProcessingError(self.error or 'GigaAM ещё не загружена.')
        checkpoint = Path(self.settings.asr_model)
        identity = file_hash(checkpoint) if checkpoint.is_file() else self.settings.asr_model
        key = self.cache.key({'sha256': info.sha256, 'model': identity, 'device': self.settings.asr_device,
                              'package': self.package_version, 'chunk': self.settings.chunk_sec,
                              'format': 'pcm_s16le-16k-mono', 'pipeline': 'chunk-windows-v2'})
        # Serialise inference: one loaded torch model, bounded CPU/GPU usage.
        with self.lock:
            cached = self.cache.get(key)
            if cached is not None:
                try:
                    segments = [Segment.model_validate(s) for s in cached]
                    validate_segments(segments, info.duration_sec)
                    return segments, True
                except (ValidationError, ValueError):
                    pass
            with TemporaryDirectory(prefix='ai-asr-') as tmp:
                wav = Path(tmp) / 'audio.wav'
                run_process([self.settings.ffmpeg, '-nostdin', '-v', 'error', '-y', '-i', str(path),
                    '-map', '0:a:0', '-vn', '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', str(wav)],
                    self.settings.process_timeout)
                segments = []
                with wave.open(str(wav), 'rb') as audio:
                    frames = audio.getnframes()
                    chunk_size = int(self.settings.chunk_sec * 16000)
                    if chunk_size <= 0 or chunk_size > 29 * 16000:
                        raise ProcessingError('Размер окна GigaAM должен быть от 0 до 29 секунд.')
                    for offset in range(0, frames, chunk_size):
                        raw = audio.readframes(chunk_size)
                        chunk_path = Path(tmp) / 'chunk.wav'
                        with wave.open(str(chunk_path), 'wb') as chunk:
                            chunk.setnchannels(1)
                            chunk.setsampwidth(2)
                            chunk.setframerate(16000)
                            chunk.writeframes(raw)
                        try:
                            text = self.result_text(self.model.transcribe(str(chunk_path)))
                        except ProcessingError:
                            raise
                        except Exception as exc:
                            raise ProcessingError('Ошибка распознавания GigaAM; проверьте ресурсы и модель.') from exc
                        start = info.audio_start_sec + offset / 16000
                        end = min(info.audio_start_sec + (offset + len(raw) / 2) / 16000, info.duration_sec)
                        if text and end > start:
                            segments.append(Segment(start=start, end=end, text=text))
                validate_segments(segments, info.duration_sec)
                self.cache.put(key, [s.model_dump() for s in segments])
                return segments, False


def transcript_text(segments: list[Segment]) -> str:
    """Сплошной текст без таймкодов: GigaAM ставит окна по 20 секунд, а не абзацы."""
    return ' '.join(segment.text.strip() for segment in segments if segment.text.strip())


def validate_segments(segments: list[Segment], duration: float):
    last_end = 0.0
    for segment in segments:
        if not all(math.isfinite(x) for x in (segment.start, segment.end)) or not (last_end <= segment.start < segment.end <= duration):
            raise ValueError('Некорректные таймкоды сегментов.')
        last_end = segment.end
