"""Расшифровка речи во всём ролике через локальный ai-service (GigaAM).

Аудио извлекается своим FFmpeg, распознаётся сервисом ai-service и приходит
обратно с таймкодами окон. Сбой распознавания не отменяет описание видеоряда:
результат получает статус и понятную причину, а описание интервалов остаётся.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

import httpx

from .config import Settings
from .logging_config import logger, request_id_context
from .providers import ProviderError
from .video_media import VideoInfo, extract_audio, timecode
from .video_models import TranscriptSegment, VideoTranscript

TRANSCRIBE_PATH = '/transcribe'
CHUNK = 64 * 1024


class TranscriptionError(Exception):
    """Сбой расшифровки с безопасным для клиента объяснением."""


def endpoint(settings: Settings) -> str:
    return settings.asr_service_url + TRANSCRIBE_PATH


def _failure(message: str, started: float) -> VideoTranscript:
    return VideoTranscript(status='error', warnings=[message], processing_time_ms=_elapsed(started))


def _elapsed(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


async def _stream(audio: Path):
    with audio.open('rb') as stream:
        while True:
            chunk = await asyncio.to_thread(stream.read, CHUNK)
            if not chunk:
                break
            yield chunk


async def request_transcript(client: httpx.AsyncClient, url: str, audio: Path, settings: Settings) -> dict:
    """Отправить дорожку в ai-service потоком и вернуть разобранный ответ."""
    headers = {'content-type': 'application/octet-stream', 'x-request-id': request_id_context.get()}
    token = settings.asr_token.get_secret_value()
    if token:
        headers['authorization'] = 'Bearer ' + token
    try:
        response = await client.post(url, content=_stream(audio), headers=headers,
                                     timeout=settings.asr_timeout_seconds)
    except httpx.TimeoutException as exc:
        raise TranscriptionError('Сервис распознавания не ответил за отведённое время.') from exc
    except httpx.HTTPError as exc:
        raise TranscriptionError('Нет связи с сервисом распознавания речи (ai-service).') from exc
    if response.status_code != 200:
        raise TranscriptionError(_error_message(response))
    try:
        payload = response.json()
    except ValueError as exc:
        raise TranscriptionError('Сервис распознавания вернул некорректный ответ.') from exc
    if not isinstance(payload, dict):
        raise TranscriptionError('Сервис распознавания вернул некорректный ответ.')
    return payload


def _error_message(response: httpx.Response) -> str:
    try:
        detail = response.json().get('detail')
    except (ValueError, AttributeError):
        detail = None
    message = f'Сервис распознавания отказал (HTTP {response.status_code}).'
    return f'{message} {detail}' if isinstance(detail, str) and detail else message


def build_transcript(payload: dict, info: VideoInfo, elapsed_ms: int) -> VideoTranscript:
    """Собрать транскрипт: таймкоды сдвигаются на реальное начало аудиодорожки."""
    offset = info.audio_offset
    segments: list[TranscriptSegment] = []
    for item in payload.get('segments') or []:
        if not isinstance(item, dict):
            raise TranscriptionError('Сервис распознавания вернул некорректные сегменты.')
        try:
            start = float(item['start']) + offset
            end = float(item['end']) + offset
        except (KeyError, TypeError, ValueError) as exc:
            raise TranscriptionError('Сервис распознавания вернул некорректные таймкоды.') from exc
        text = str(item.get('text', '')).strip()
        if not text or not end > start:
            continue
        segments.append(TranscriptSegment(start_seconds=round(start, 4), end_seconds=round(end, 4),
                                          start=timecode(start), end=timecode(end), text=text))
    warnings = [str(x) for x in payload.get('warnings') or [] if isinstance(x, str)]
    full_text = payload.get('text')
    if full_text is not None and not isinstance(full_text, str):
        raise TranscriptionError('Сервис распознавания вернул некорректный текст.')
    if not full_text or not full_text.strip():
        full_text = ' '.join(segment.text for segment in segments)
    if not segments and not full_text:
        return VideoTranscript(status='empty', text='', timeline='', model=str(payload.get('model', '')),
                               device=str(payload.get('device', '')), duration_seconds=info.duration,
                               cached=bool(payload.get('cached')), processing_time_ms=elapsed_ms,
                               warnings=warnings or ['Речь не распознана: в аудио нет различимой речи.'])
    warnings.append('Таймкоды — границы окон распознавания, а не точное начало фразы.' if segments
                    else 'Сервис вернул полный текст без таймкодов.')
    return VideoTranscript(status='success', segments=segments,
                           text=full_text,
                           timeline='\n'.join(f'[{s.start}–{s.end}] {s.text}' for s in segments),
                           model=str(payload.get('model', '')), device=str(payload.get('device', '')),
                           language=str(payload.get('language', 'ru')), cached=bool(payload.get('cached')),
                           duration_seconds=info.duration, processing_time_ms=elapsed_ms, warnings=warnings)


async def transcribe_video(path: Path, info: VideoInfo, directory: Path, settings: Settings,
                           client: httpx.AsyncClient | None = None) -> VideoTranscript:
    """Расшифровать речь всего ролика. Никогда не рушит задачу описания видео."""
    if not settings.asr_enabled:
        return VideoTranscript(status='disabled',
                               warnings=['Расшифровка речи отключена (ASR_ENABLED=false).'])
    if not info.has_audio:
        return VideoTranscript(status='no_audio', warnings=['В видео нет аудиодорожки: расшифровывать нечего.'])
    started = time.monotonic()
    audio = directory / 'audio.wav'
    try:
        await extract_audio(path, audio, settings)
        if audio.stat().st_size > settings.asr_max_audio_mb * 1024 * 1024:
            return _failure(f'Аудиодорожка больше {settings.asr_max_audio_mb} МБ: расшифровка пропущена.', started)
        url = endpoint(settings)
        if client is None:
            async with httpx.AsyncClient(follow_redirects=False) as temporary:
                payload = await request_transcript(temporary, url, audio, settings)
        else:
            payload = await request_transcript(client, url, audio, settings)
        transcript = build_transcript(payload, info, _elapsed(started))
    except ProviderError as exc:
        return _failure('Не удалось извлечь аудиодорожку: ' + exc.message, started)
    except TranscriptionError as exc:
        logger.warning('video.transcription_failed', extra={'fields': {'reason': str(exc)}})
        return _failure(str(exc), started)
    except Exception:
        logger.exception('video.transcription_error')
        return _failure('Внутренняя ошибка расшифровки; описание видеоряда не затронуто.', started)
    finally:
        audio.unlink(missing_ok=True)
    logger.info('video.transcription_completed', extra={'fields': {
        'status': transcript.status, 'segments': len(transcript.segments), 'model': transcript.model,
        'device': transcript.device, 'cached': transcript.cached, 'duration_ms': transcript.processing_time_ms}})
    return transcript
