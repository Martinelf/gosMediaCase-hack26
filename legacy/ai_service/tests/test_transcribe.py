"""Офлайн-проверки служебного /transcribe для сервиса описания видеоряда.

Сокеты не нужны: маршрут вызывается напрямую с объектом запроса, который отдаёт
тело теми же чанками, что и настоящий ASGI-сервер.
"""
import asyncio
import io
import wave
from pathlib import Path

import pytest
from fastapi import HTTPException

from ai_service.app.config import Settings
from ai_service.app.main import create_app
from ai_service.app.schemas.asr import TranscribeResponse
from ai_service.app.utils.files import ProcessingError


class FakeRequest:
    def __init__(self, chunks, headers=None):
        self.headers = headers or {}
        self.chunks = list(chunks)

    async def stream(self):
        for chunk in self.chunks:
            yield chunk


class Model:
    """Заглушка вместо GigaAM: проверяется транспорт, а не качество распознавания."""

    def __init__(self, text='Синтетическая речь без знаков препинания'):
        self.text, self.calls = text, 0

    def transcribe(self, path):
        self.calls += 1
        with wave.open(path, 'rb') as audio:
            assert audio.getframerate() == 16000 and audio.getnchannels() == 1
        return self.text


def wav_bytes(seconds=2.5):
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b'\x00\x00' * int(16000 * seconds))
    return stream.getvalue()


@pytest.fixture
def app(tmp_path):
    settings = Settings(storage_root=tmp_path, cache_root=tmp_path / 'cache', asr_enabled=True,
                        transcribe_max_bytes=1024 * 1024)
    application = create_app(settings)
    application.state.service.asr.model = Model()
    return application


def call(app, path, request):
    return asyncio.run(next(route.endpoint for route in app.routes if route.path == path)(request))


def test_transcribe_streams_audio_and_returns_timed_segments(app):
    data = wav_bytes(2.5)
    response = call(app, '/transcribe', FakeRequest([data[:7], data[7:]]))
    assert isinstance(response, TranscribeResponse)
    assert response.model == app.state.service.settings.asr_model
    assert response.duration_sec == pytest.approx(2.5)
    assert len(response.segments) == 1
    assert response.segments[0].start == 0 and response.segments[0].end == pytest.approx(2.5)
    assert response.text == 'Синтетическая речь без знаков препинания'
    assert response.cached is False and response.warnings == []
    assert app.state.service.asr.model.calls == 1


def test_transcribe_reuses_cached_result(app):
    data = wav_bytes(1)
    first = call(app, '/transcribe', FakeRequest([data]))
    second = call(app, '/transcribe', FakeRequest([data]))
    assert first.cached is False and second.cached is True
    assert second.segments == first.segments
    assert app.state.service.asr.model.calls == 1


def test_transcribe_rejects_empty_and_oversized_bodies(app):
    with pytest.raises(HTTPException) as empty:
        call(app, '/transcribe', FakeRequest([b'']))
    assert empty.value.status_code == 422
    app.state.service.settings.transcribe_max_bytes = 4
    with pytest.raises(HTTPException) as big:
        call(app, '/transcribe', FakeRequest([b'x' * 8]))
    assert big.value.status_code == 413


def test_transcribe_keeps_long_text_and_repeated_phrases_through_last_audio_window(app):
    model = Model('Повтор. Повтор. ' * 5000 + 'КОНЕЦ ПОЛНОЙ РАСШИФРОВКИ')
    app.state.service.asr.model = model
    app.state.service.settings.chunk_sec = 1
    response = call(app, '/transcribe', FakeRequest([wav_bytes(2.5)]))
    assert model.calls > 1
    assert len(response.segments) == model.calls
    assert response.segments[-1].end == pytest.approx(2.5)
    assert response.text == ' '.join([model.text] * model.calls)
    assert response.text.endswith('КОНЕЦ ПОЛНОЙ РАСШИФРОВКИ')


def test_transcribe_requires_service_token(app):
    app.state.service.settings.transcribe_token = 'service-secret'
    with pytest.raises(HTTPException) as denied:
        call(app, '/transcribe', FakeRequest([wav_bytes(1)]))
    assert denied.value.status_code == 401
    allowed = call(app, '/transcribe', FakeRequest([wav_bytes(1)],
        headers={'authorization': 'Bearer service-secret'}))
    assert allowed.segments


def test_transcribe_reports_unreadable_media_and_disabled_asr(app):
    with pytest.raises(ProcessingError):
        call(app, '/transcribe', FakeRequest([b'not a media file']))
    app.state.service.settings.asr_enabled = False
    with pytest.raises(ProcessingError) as disabled:
        call(app, '/transcribe', FakeRequest([wav_bytes(1)]))
    assert 'отключено' in str(disabled.value)
