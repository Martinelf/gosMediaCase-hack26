"""Проверки расшифровки речи: сдвиг таймкодов, отказы и сквозная задача с аудио."""
import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.main import create_app
from app.transcription import TranscriptionError, build_transcript, transcribe_video
from app.video_media import VideoInfo, timecode
from app.video_models import ClipDescription


INFO = VideoInfo(6.0, 160, 90, 0, has_audio=True, audio_offset=0.5)
PAYLOAD = {'model': 'v3_e2e_ctc', 'device': 'cpu', 'language': 'ru', 'duration_sec': 2.0, 'cached': False,
           'segments': [{'start': 0.0, 'end': 1.5, 'text': ' Первый фрагмент '},
                        {'start': 1.5, 'end': 2.0, 'text': 'Второй.'}],
           'text': 'Первый фрагмент Второй.', 'warnings': []}


def needs_ffmpeg():
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('Native FFmpeg is not installed')


def clip_with_audio(path: Path, seconds=6):
    subprocess.run(['ffmpeg', '-hide_banner', '-v', 'error', '-f', 'lavfi', '-i',
        f'testsrc2=size=160x90:rate=5:duration={seconds}', '-f', 'lavfi', '-i',
        f'sine=frequency=440:duration={seconds}', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac',
        '-shortest', '-y', str(path)], check=True, capture_output=True, timeout=60)
    return path


def settings_with(url='http://asr.test:8001', token=''):
    return Settings(_env_file=None, yandex_api_key='test-only-key', yandex_folder_id='test-folder',
                    asr_service_url=url, asr_token=token, asr_timeout_seconds=30, log_file=Path('unused.log'))


def test_build_transcript_shifts_timestamps_and_builds_timeline():
    transcript = build_transcript(PAYLOAD, INFO, 12)
    assert transcript.status == 'success' and len(transcript.segments) == 2
    # Аудиодорожка начинается на 0.5 с позже файла — окна сдвинуты на место.
    assert transcript.segments[0].start_seconds == 0.5 and transcript.segments[0].end_seconds == 2.0
    assert transcript.segments[1].end_seconds == 2.5
    assert transcript.segments[0].start == timecode(0.5)
    assert transcript.text == 'Первый фрагмент Второй.'
    first, second = transcript.segments
    assert transcript.timeline.splitlines() == [f'[{first.start}–{first.end}] Первый фрагмент',
                                               f'[{second.start}–{second.end}] Второй.']
    assert (transcript.model, transcript.device, transcript.language) == ('v3_e2e_ctc', 'cpu', 'ru')
    assert transcript.processing_time_ms == 12
    assert any('окон' in warning for warning in transcript.warnings)


def test_build_transcript_marks_silence_and_rejects_broken_payload():
    empty = build_transcript({'segments': []}, INFO, 1)
    assert empty.status == 'empty' and empty.segments == [] and empty.timeline == ''
    assert empty.warnings and 'Речь не распознана' in empty.warnings[0]
    with pytest.raises(TranscriptionError):
        build_transcript({'segments': [{'start': 'нет', 'end': 1, 'text': 'x'}]}, INFO, 1)
    with pytest.raises(TranscriptionError):
        build_transcript({'segments': ['строка вместо объекта']}, INFO, 1)


def test_full_upstream_text_is_preserved_even_if_timed_segments_differ_or_are_missing():
    full = 'Повтор. Повтор.\n' * 6000 + 'КОНЕЦ ПОЛНОЙ РАСШИФРОВКИ'
    transcript = build_transcript({**PAYLOAD, 'text': full}, INFO, 1)
    assert transcript.text == full
    without_times = build_transcript({'segments': [], 'text': full}, INFO, 1)
    assert without_times.status == 'success' and without_times.text == full
    assert without_times.timeline == ''


def test_transcribe_video_streams_extracted_audio_with_token(tmp_path):
    needs_ffmpeg()
    directory, source = tmp_path / 'job', tmp_path / 'clip.mp4'
    directory.mkdir()
    clip_with_audio(source, seconds=2)
    seen = {}

    def handler(request):
        seen.update(path=request.url.path, type=request.headers.get('content-type'),
                    auth=request.headers.get('authorization'), body=len(request.content))
        return httpx.Response(200, json=PAYLOAD)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await transcribe_video(source, INFO, directory, settings_with(token='secret-token'), client)

    transcript = asyncio.run(run())
    assert transcript.status == 'success' and len(transcript.segments) == 2
    assert seen['path'] == '/transcribe' and seen['type'] == 'application/octet-stream'
    assert seen['auth'] == 'Bearer secret-token'
    # Уходит WAV 16 кГц моно (~64 КБ на 2 секунды), а не исходный ролик.
    assert 60_000 < seen['body'] < 70_000
    assert not (directory / 'audio.wav').exists()


@pytest.mark.parametrize('status,detail,expected', [
    (503, 'Сервис распознавания занят.', 'HTTP 503'),
    (422, 'Распознавание речи отключено (AI_ASR_ENABLED=false).', 'отключено')])
def test_transcribe_video_reports_service_refusal(tmp_path, status, detail, expected):
    needs_ffmpeg()
    directory, source = tmp_path / 'job', tmp_path / 'clip.mp4'
    directory.mkdir()
    clip_with_audio(source, seconds=2)

    async def run():
        transport = httpx.MockTransport(lambda request: httpx.Response(status, json={'detail': detail}))
        async with httpx.AsyncClient(transport=transport) as client:
            return await transcribe_video(source, INFO, directory, settings_with(), client)

    transcript = asyncio.run(run())
    assert transcript.status == 'error' and expected in transcript.warnings[0]


def test_transcribe_video_reports_unreachable_service_and_skips_without_audio(tmp_path):
    needs_ffmpeg()
    directory, source = tmp_path / 'job', tmp_path / 'clip.mp4'
    directory.mkdir()
    clip_with_audio(source, seconds=2)

    def offline(request):
        raise httpx.ConnectError('нет соединения', request=request)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(offline)) as client:
            return await transcribe_video(source, INFO, directory, settings_with(), client)

    transcript = asyncio.run(run())
    assert transcript.status == 'error' and 'Нет связи' in transcript.warnings[0]
    silent = asyncio.run(transcribe_video(source, VideoInfo(6.0, 160, 90, 0), directory, settings_with(), None))
    assert silent.status == 'no_audio' and 'нет аудиодорожки' in silent.warnings[0]
    disabled = asyncio.run(transcribe_video(source, INFO, directory,
                                            settings_with().model_copy(update={'asr_enabled': False}), None))
    assert disabled.status == 'disabled'


def test_video_job_produces_description_and_separate_transcript_files(settings, provider, tmp_path):
    needs_ffmpeg()
    clip = clip_with_audio(tmp_path / 'clip.mp4')
    asr_calls = []
    full_text = 'Повтор. Повтор.\n' * 6000 + 'КОНЕЦ ПОЛНОЙ РАСШИФРОВКИ'

    async def describe(frames, start, end, budget):
        budget.consume()
        return ClipDescription(description='В кадре видна тестовая таблица и меняется цвет фона.')
    provider.describe_video = describe

    def asr(request):
        asr_calls.append(request.url.path)
        return httpx.Response(200, json={**PAYLOAD, 'text': full_text})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(asr)) as asr_client:
            app = create_app(settings, provider, http=asr_client)
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app, client=('127.0.0.1', 5000))
                async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
                    upload = await client.post('/api/videos', content=clip.read_bytes(),
                                               headers={'Content-Type': 'video/mp4'})
                    assert upload.status_code == 202, upload.text
                    job = app.state.video_jobs.jobs[upload.json()['job_id']]
                    await job.task
                    status = (await client.get('/api/videos/' + job.id)).json()
                    responses = {key: await client.get(url) for key, url in status['result']['files'].items()}
                    bad_format = await client.get(f'/api/videos/{job.id}/transcript?format=pdf')
                    unknown = await client.get('/api/videos/unknown/transcript')
                    return job.id, status, responses, bad_format, unknown

    async def scenario():
        job_id, status, responses, bad_format, unknown = await run()
        assert status['status'] == 'completed', status
        result = status['result']
        assert result['transcription']['status'] == 'success'
        assert result['transcription']['segments'][0]['text'] == 'Первый фрагмент'
        assert any('отдельным файлом' in warning for warning in result['warnings'])
        assert set(result['files']) == {'description_md', 'description_json', 'transcript_txt', 'transcript_json'}
        bodies = {key: response.text for key, response in responses.items()}
        assert bodies['description_md'].startswith('**00:00')
        description_json = json.loads(bodies['description_json'])
        assert 'transcription' not in description_json and description_json['segments']
        assert result['transcription']['text'] == full_text
        assert bodies['transcript_txt'] == full_text + '\n'
        transcript_json = json.loads(bodies['transcript_json'])
        assert transcript_json['status'] == 'success' and transcript_json['text'] == full_text
        for key in ('description_md', 'transcript_txt', 'transcript_json'):
            assert responses[key].headers['content-type'].startswith(('text/', 'application/json'))
            assert 'attachment' in responses[key].headers['content-disposition']
        assert bad_format.status_code == 422 and unknown.status_code == 404
        assert job_id

    asyncio.run(scenario())
    assert asr_calls == ['/transcribe']
