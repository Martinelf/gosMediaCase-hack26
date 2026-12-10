import asyncio
import json

import httpx

import app.folder_checks as folder_checks
from app.folder_checks import Decision
from app.images import PreparedImage
from app.main import create_app
from app.providers import CallBudget, YandexProvider, parse_model_json
from app.video_media import Frame, Interval, VideoInfo
from app.video_models import ClipDescription, VideoTranscript


def test_parse_model_json_extracts_wrapped_and_fenced_json():
    raw = 'Вот результат проверки:\n```json\n{"status": "match", "reason": "Тема подтверждена."}\n```\nГотово.'
    parsed = parse_model_json(raw, Decision)
    assert parsed.status == 'match'
    assert parsed.reason == 'Тема подтверждена.'


def test_parse_model_json_normalizes_leading_slash_keys():
    raw = '{"/status": "mismatch", "reason": "Тема не совпадает."}'
    parsed = parse_model_json(raw, Decision)
    assert parsed.status == 'mismatch'
    assert parsed.reason == 'Тема не совпадает.'


def test_chat_response_uses_target_schema_shape_for_decision(settings):
    captured = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured['payload'] = json.loads(request.content.decode('utf-8'))
        return httpx.Response(200, json={
            'choices': [{'finish_reason': 'stop', 'message': {'content': '{"status": "match", "reason": "Ок"}'}}],
            'usage': {'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15},
        })

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = YandexProvider(settings, client)
            result = await provider.response(
                settings.vision_model,
                'Проверь тему',
                [{'type': 'input_text', 'text': '{}'}],
                Decision,
                CallBudget(5),
                stage='folder_semantic',
                max_output_tokens=256,
                reasoning_effort='none',
                api='chat_completions',
            )
            assert result.status == 'match'
            assert result.reason == 'Ок'

    asyncio.run(run())
    system_prompt = captured['payload']['messages'][0]['content']
    assert '"status"' in system_prompt
    assert '"reason"' in system_prompt
    assert '{"description": ""}' not in system_prompt


def test_folder_checks_verdicts_modes_and_extras(settings, monkeypatch, tmp_path):
    class FolderStubProvider:
        async def describe_video(self, frames, start, end, budget):
            return ClipDescription(description='В кадре обсуждение туризма в Сибири.')

        async def response(self, model, instructions, content, schema, budget, **kwargs):
            return Decision(status='match', reason='Тема сюжета подтверждена.')

    monkeypatch.setattr(folder_checks, 'process_document', lambda *args, **kwargs: {
        'status': 'success',
        'pages': [{'page': 1, 'text': 'Общее количество телевизионных сюжетов 3'}],
        'extraction': {
            'requires_review': False,
            'warnings': [],
            'rows': [
                {'row_number': 1, 'theme': 'Туризм в Сибири', 'duration_seconds': 60, 'duration_raw': '01:00',
                 'main_air_date': '01.04.2026', 'main_air_time': '19:00', 'warnings': []},
                {'row_number': 2, 'theme': 'Космос', 'duration_seconds': 60, 'duration_raw': '01:00',
                 'main_air_date': '02.04.2026', 'main_air_time': '19:00', 'warnings': []},
                {'row_number': 3, 'theme': 'Отсутствующий сюжет', 'duration_seconds': 60, 'duration_raw': '01:00',
                 'main_air_date': '03.04.2026', 'main_air_time': '19:00', 'warnings': []},
            ],
        },
    })

    async def fake_prepare_video(path, directory, _settings):
        duration = 75.0 if path.name == '01.mp4' or '01' in str(path) else 40.0
        # Determine duration by original file size written in test: 01.mp4=10 bytes, 02.mp4=5 bytes
        size = path.stat().st_size
        duration = 75.0 if size >= 10 else 40.0
        frame = Frame(time=1.0, path=tmp_path / 'f.jpg')
        return (
            VideoInfo(duration=duration, width=1280, height=720, stream_index=0, has_audio=True),
            [frame],
            [Interval(start=0.0, end=10.0, frames=[frame])],
        )

    async def fake_probe(path, _settings):
        size = path.stat().st_size
        return VideoInfo(duration=75.0 if size >= 10 else 40.0, width=1280, height=720, stream_index=0, has_audio=True)

    monkeypatch.setattr(folder_checks, 'prepare_video', fake_prepare_video)
    monkeypatch.setattr(folder_checks, 'probe', fake_probe)
    monkeypatch.setattr(folder_checks, 'load_frame', lambda f: PreparedImage(data=b'jpg', mime='image/jpeg', width=1280, height=720))

    async def fake_transcribe(path, info, directory, _settings, client):
        return VideoTranscript(status='success', text='Обсуждение туризма в Сибири.', warnings=[])

    monkeypatch.setattr(folder_checks, 'transcribe_video', fake_transcribe)

    async def run():
        app = create_app(settings, FolderStubProvider())
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                created = await client.post('/api/folder-checks', json={'media': 'both', 'models': 'yandex', 'skip_pdf': False})
                assert created.status_code == 201
                job_id = created.json()['id']

                assert (await client.post(f'/api/folder-checks/{job_id}/files?name=scan.pdf', content=b'%PDF')).status_code == 200
                prep = await client.post(f'/api/folder-checks/{job_id}/prepare')
                assert prep.status_code == 200
                assert len(prep.json()['rows']) == 3

                assert (await client.post(f'/api/folder-checks/{job_id}/files?name=01.mp4', content=b'0123456789')).status_code == 200
                assert (await client.post(f'/api/folder-checks/{job_id}/files?name=02.mp4', content=b'01234')).status_code == 200

                started = await client.post(f'/api/folder-checks/{job_id}/start', json=['99.mp4'])
                assert started.status_code == 202

                for _ in range(30):
                    state = (await client.get(f'/api/folder-checks/{job_id}')).json()
                    if state['status'] in ('completed', 'failed'):
                        break
                    await asyncio.sleep(0.05)

                assert state['status'] == 'completed'
                assert state['verdict'] == 'red'
                assert state['extras'] == ['99.mp4']
                rows = {r['number']: r for r in state['rows']}
                # 01.mp4 is longer (75s >= 60s) and matches theme -> green
                assert rows[1]['status'] == 'green', rows[1]
                # 02.mp4 is shorter (40s < 60s) -> yellow
                assert rows[2]['status'] == 'yellow'
                # 03.mp4 is missing -> red
                assert rows[3]['status'] == 'red'

    asyncio.run(run())


def test_folder_checks_skip_pdf_uses_preset_rows(settings):
    async def run():
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                created = await client.post('/api/folder-checks', json={'media': 'both', 'models': 'yandex'})
                assert created.status_code == 201
                job_id = created.json()['id']

                prep = await client.post(f'/api/folder-checks/{job_id}/prepare')
                assert prep.status_code == 200
                rows = prep.json()['rows']
                assert [r['number'] for r in rows] == [1, 2]
                assert rows[0]['expected_seconds'] == 184
                assert 'Сибири' in rows[0]['theme']
                assert rows[1]['expected_seconds'] == 167
                assert 'космоса' in rows[1]['theme']

    asyncio.run(run())
