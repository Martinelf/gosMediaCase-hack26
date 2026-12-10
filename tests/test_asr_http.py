import asyncio
import io
import shutil
import wave

import httpx
import pytest

from asr.config import Settings
from asr.main import create_app


def test_standalone_asr_http_is_ready_without_gigachat_and_returns_full_text(tmp_path):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('Native FFmpeg required')
    text = 'Повтор. Повтор. ' * 5000 + 'Последняя строка.'

    class Model:
        def transcribe(self, path):
            return text

    audio = io.BytesIO()
    with wave.open(audio, 'wb') as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(b'\x00\x00' * 16000)

    async def run():
        app = create_app(Settings(cache_root=tmp_path, asr_enabled=True, transcribe_token=''))
        app.state.service.asr.model = Model()
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                assert (await client.get('/ready')).status_code == 200
                response = await client.post('/transcribe', content=audio.getvalue(),
                                             headers={'content-type': 'application/octet-stream'})
                assert response.status_code == 200, response.text
                assert response.json()['text'] == text
                assert response.json()['segments'][-1]['end'] == 1
                assert (await client.post('/check-documents', json={})).status_code == 404
    asyncio.run(run())
