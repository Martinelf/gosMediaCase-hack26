from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from importlib.metadata import version
from array import array
import inspect
import json
import logging
import math
import threading
import sys
import wave
from pydantic import ValidationError
from .config import Settings
from .models import Segment
from .utils import JsonCache, ProcessingError, file_hash, run_process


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
                download_root = self.settings.cache_root / 'gigaam'
                model_source = self.settings.asr_model
                if self.settings.asr_local_only:
                    checkpoint = Path(model_source)
                    if not checkpoint.is_file():
                        checkpoint = download_root / (model_source + '.ckpt')
                    if not checkpoint.is_file():
                        raise ProcessingError('Локальные веса GigaAM не найдены. Скачивание отключено (GIGAAM_LOCAL_ONLY=true).')
                    if self.settings.asr_model == 'v3_e2e_ctc' and not (
                            checkpoint.parent / 'v3_e2e_ctc_tokenizer.model').is_file():
                        raise ProcessingError('Локальный токенизатор v3_e2e_ctc не найден. Скачивание отключено.')
                    # The upstream local-checkpoint loader never downloads weights.
                    model_source = str(checkpoint.resolve())
                import gigaam
                self.package_version = version('gigaam')
                model = gigaam.load_model(model_source, device=self.settings.asr_device,
                                          fp16_encoder=False,
                                          download_root=str(download_root),
                                          language=self.settings.asr_language)
                # Full-context inference with FP32 weights, without streaming or quantization.
                model.float()
                model.cfg.encoder_autocast_dtype = 'float32'
                model.eval()
                self.model = model
                self.error = ''
            except Exception as exc:
                logging.getLogger(__name__).exception('GigaAM model loading failed')
                chain, current = [], exc
                while current is not None and current not in chain:
                    chain.append(current)
                    current = current.__cause__ or current.__context__
                details = ' '.join(str(item).lower() for item in chain)
                if isinstance(exc, ProcessingError):
                    self.error = str(exc)
                elif any(isinstance(item, MemoryError) for item in chain) or any(
                        reason in details for reason in ('not enough memory', 'out of memory', 'cannot allocate memory')):
                    self.error = ('Недостаточно памяти для загрузки GigaAM. Освободите ОЗУ; '
                                  'на Windows также проверьте свободное место и размер файла подкачки. '
                                  'Модель не загружена; точность автоматически не понижается.')
                else:
                    self.error = 'Не удалось загрузить GigaAM. Проверьте asr/requirements.txt, локальные веса и совместимость torch/torchaudio.'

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
                              'language': self.settings.asr_language, 'precision': 'float32',
                              'format': 'pcm_s16le-16k-mono', 'pipeline': 'pause-windows-v3-fulltext'})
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
                    # The dual-head models accept an explicit language. Older GigaAM
                    # checkpoints remain usable with their original transcribe API.
                    kwargs = {'language': self.settings.asr_language} if 'language' in inspect.signature(
                        self.model.transcribe).parameters else {}
                    for offset, raw in audio_windows(audio, self.settings.chunk_sec):
                        chunk_path = Path(tmp) / 'chunk.wav'
                        with wave.open(str(chunk_path), 'wb') as chunk:
                            chunk.setnchannels(1)
                            chunk.setsampwidth(2)
                            chunk.setframerate(16000)
                            chunk.writeframes(raw)
                        try:
                            text = self.result_text(self.model.transcribe(str(chunk_path), **kwargs))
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
    """Весь распознанный текст, без суммаризации и ограничения числа символов."""
    return ' '.join(segment.text.strip() for segment in segments if segment.text.strip())


def audio_windows(audio: wave.Wave_read, max_seconds: float):
    """Cover every PCM sample, preferring pauses to cuts inside spoken words.

    Silence only chooses boundaries; no VAD gate drops quiet speech or audio.
    Continuous speech without a pause still requires a cut at the model's limit.
    """
    rate = audio.getframerate()
    if not math.isfinite(max_seconds) or not 0 < max_seconds <= 29:
        raise ProcessingError('Размер окна GigaAM должен быть от 0 до 29 секунд.')
    chunk_size = int(max_seconds * rate)
    if chunk_size < 1:
        raise ProcessingError('Размер окна GigaAM меньше одного отсчёта аудио.')
    frames, offset = audio.getnframes(), 0
    while offset < frames:
        audio.setpos(offset)
        raw = audio.readframes(chunk_size)
        count = len(raw) // 2
        if not count:
            raise ProcessingError('Аудиофайл обрывается до заявленной длительности.')
        if offset + count < frames:
            count = pause_cut(raw, rate)
            raw = raw[:count * 2]
        yield offset, raw
        offset += count


def pause_cut(raw: bytes, rate: int) -> int:
    """Pick the last >=200ms quiet interval in the second half of a PCM16 window."""
    samples = array('h', raw)
    if sys.byteorder != 'little':
        samples.byteswap()
    block = max(1, round(0.02 * rate))
    minimum = round(0.2 * rate)
    threshold_squared = (32768 * 10 ** (-42 / 20)) ** 2
    silence_start = None
    cuts = []
    for start in range(len(samples) // 2, len(samples), block):
        values = samples[start:start + block]
        quiet = sum(value * value for value in values) / len(values) <= threshold_squared
        if quiet and silence_start is None:
            silence_start = start
        end = min(start + block, len(samples))
        if silence_start is not None and (not quiet or end == len(samples)):
            silence_end = start if not quiet else end
            if silence_end - silence_start >= minimum:
                cuts.append((silence_start + silence_end) // 2)
            silence_start = None
    return cuts[-1] if cuts else len(samples)


def validate_segments(segments: list[Segment], duration: float):
    last_end = 0.0
    for segment in segments:
        if not all(math.isfinite(x) for x in (segment.start, segment.end)) or not (last_end <= segment.start < segment.end <= duration):
            raise ValueError('Некорректные таймкоды сегментов.')
        last_end = segment.end
