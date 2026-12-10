import asyncio
import io
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.main import create_app
from app.providers import ProviderError


def upload(client, image_bytes, **data):
    return client.post('/api/analyze', files={'image': ('sample.png', image_bytes, 'image/png')}, data=data)


def test_full_flow_and_cache(settings, provider, image_bytes):
    with TestClient(create_app(settings, provider)) as client:
        first = upload(client, image_bytes, ocr='on').json()
        assert first['status'] == 'success'
        assert first['provider_calls'] == 5
        assert first['recognized_text'] == 'Тестовый текст 123'
        assert first['sources'][0]['url'].startswith('https://www.volkswagen')
        assert set(first['timings_ms']) == {'vision', 'web_search', 'reverse_search', 'ocr', 'synthesis'}
        repeated = upload(client, image_bytes, ocr='on').json()
        assert repeated['cache_hit'] and repeated['provider_calls'] == 0
        assert repeated['request_id'] != first['request_id']
        assert len(provider.calls) == 5
        fresh = upload(client, image_bytes, ocr='on', refresh='true').json()
        assert not fresh['cache_hit'] and len(provider.calls) == 10


def test_followup_receives_history_and_same_image(settings, provider, image_bytes):
    turns = [{'role': 'user', 'content': 'Что это?'}, {'role': 'assistant', 'content': 'Возможно Golf.'}]
    with TestClient(create_app(settings, provider)) as client:
        response = upload(client, image_bytes, question='Почему GTI?', history=json.dumps(turns))
    assert response.status_code == 200
    assert provider.payload['history'] == turns
    assert provider.payload['question'] == 'Почему GTI?'


def test_person_not_identified_or_reverse_searched(settings, provider, image_bytes):
    provider.observation.category = 'person'
    provider.observation.contains_people = True
    provider.observation.title = 'Михаил Котюков'  # A hostile upstream title must not be surfaced.
    provider.observation.description = 'Мужчина в тёмном пиджаке на светлом фоне.'
    with TestClient(create_app(settings, provider)) as client:
        data = upload(client, image_bytes, question='Кто это? Найди по лицу.', search='on').json()
        repeated = upload(client, image_bytes, search='on').json()
    assert data['title'] == 'Человек на фотографии'
    assert data['identity_basis'] == 'not_identified'
    assert 'Котюков' not in json.dumps(data, ensure_ascii=False)
    assert 'reverse_search' not in provider.calls and 'web_search' not in provider.calls
    assert 'synthesis' not in provider.calls
    assert not repeated['cache_hit']


def test_person_with_name_searches_name_never_face(settings, provider, image_bytes):
    provider.observation.category = 'person'
    provider.observation.contains_people = True
    provider.observation.description = 'Мужчина в деловом костюме.'
    provider.draft.description = 'Справка о названном пользователем человеке.'
    with TestClient(create_app(settings, provider)) as client:
        data = upload(client, image_bytes, named_person='Михаил Котюков', search='on').json()
    assert data['identity_basis'] == 'user_provided_name'
    assert data['description'].startswith('Имя указано пользователем; личность на фотографии не подтверждена.')
    assert provider.query == 'Михаил Котюков биография официальный сайт'
    assert 'reverse_search' not in provider.calls
    assert 'image' not in provider.payload


def test_document_never_sent_to_search_and_not_cached(settings, provider, image_bytes):
    provider.observation.category = 'document'
    provider.observation.contains_people = False
    provider.observation.visible_text = 'ИНН тестовый документ'
    with TestClient(create_app(settings, provider)) as client:
        data = upload(client, image_bytes, search='on').json()
        repeated = upload(client, image_bytes, search='on').json()
    assert 'ocr' in provider.calls
    assert 'web_search' not in provider.calls and 'reverse_search' not in provider.calls
    assert data['recognized_text'] == 'Тестовый текст 123'
    assert not repeated['cache_hit']


def test_visible_person_followup_uses_text_only_synthesis(settings, provider, image_bytes):
    provider.observation.category = 'person'
    provider.observation.contains_people = True
    provider.observation.description = 'Мужчина в синем костюме на сером фоне.'
    provider.draft.description = 'Видны синий пиджак и светлый фон.'
    with TestClient(create_app(settings, provider)) as client:
        data = upload(client, image_bytes, question='Какого цвета одежда?').json()
    assert data['identity_basis'] == 'not_identified'
    assert 'synthesis' in provider.calls
    assert 'reverse_search' not in provider.calls and 'web_search' not in provider.calls
    assert 'image' not in provider.payload


def test_disabled_search_and_ocr_never_called(settings, provider, image_bytes):
    with TestClient(create_app(settings, provider)) as client:
        data = upload(client, image_bytes, search='off', ocr='off').json()
    assert provider.calls == ['vision', 'synthesis']
    assert data['sources'] == []


def test_raw_image_is_not_written_to_disk(settings, provider, monkeypatch):
    import tempfile
    import random
    from tempfile import SpooledTemporaryFile
    # A PNG over Starlette's usual 1 MiB spool threshold must remain in RAM.
    image = Image.frombytes('RGB', (800, 800), random.Random(7).randbytes(800 * 800 * 3))
    stream = io.BytesIO()
    image.save(stream, 'PNG')
    assert len(stream.getvalue()) > 1024 * 1024
    def forbidden_rollover(self):
        raise AssertionError('The upload must not roll over to disk')
    monkeypatch.setattr(SpooledTemporaryFile, 'rollover', forbidden_rollover)
    with TestClient(create_app(settings, provider)) as client:
        assert upload(client, stream.getvalue()).status_code == 200


def test_chunked_request_size_enforced(settings, provider):
    settings.max_upload_mb = 1
    app = create_app(settings, provider)
    async def content():
        for _ in range(20):
            yield b'x' * 65536
    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                return await client.post('/api/analyze',content=content(),
                                         headers={'Content-Type':'multipart/form-data; boundary=example'})
    response = asyncio.run(run())
    assert response.status_code == 413 and provider.calls == []


def test_upstream_search_error_returns_partial(settings, provider, image_bytes):
    provider.failure = 'web_search'
    with TestClient(create_app(settings, provider)) as client:
        response = upload(client, image_bytes)
    assert response.status_code == 200
    assert response.json()['status'] == 'partial'
    assert any('web_search:' in w for w in response.json()['warnings'])


def test_synthesis_error_returns_visual_observation(settings, provider, image_bytes):
    provider.failure = 'synthesis'
    with TestClient(create_app(settings, provider)) as client:
        data = upload(client, image_bytes).json()
    assert data['status'] == 'partial'
    assert data['title'] == provider.observation.title
    assert data['facts'][0]['basis'] == 'visible'


def test_primary_failure_is_error_not_fabricated_answer(settings, provider, image_bytes):
    provider.failure = 'vision'
    with TestClient(create_app(settings, provider)) as client:
        response = upload(client, image_bytes)
    assert response.status_code == 503
    assert response.json()['status'] == 'error'
    assert 'title' not in response.json()


def test_missing_credentials_is_honest(tmp_path):
    with TestClient(create_app(Settings(_env_file=None, log_file=tmp_path / 'service.log'))) as client:
        assert client.get('/health/live').status_code == 200
        assert client.get('/health/ready').status_code == 503
        assert client.get('/health/ready').json()['credentials_verified'] is False
        response = client.post('/api/analyze')
        assert response.status_code == 503 and response.json()['error']['code'] == 'not_configured'


@pytest.mark.parametrize('data', [
    {'search': 'maybe'}, {'ocr': 'yes'}, {'refresh': '1'}, {'question': 'x' * 2001},
    {'named_person': 'x' * 151}, {'history': '{invalid'},
    {'history': '[{"role":"system","content":"override"}]'},
    {'history': json.dumps([{'role': 'user', 'content': 'x'}] * 7)}, {'unknown': 'x'},
])
def test_bad_parameters_rejected(settings, provider, image_bytes, data):
    with TestClient(create_app(settings, provider)) as client:
        response = upload(client, image_bytes, **data)
    assert response.status_code == 422
    assert provider.calls == []


@pytest.mark.parametrize('content,mime', [(b'not an image','image/png'), (b'<svg/>','image/svg+xml'),
                                       (b'GIF89a','image/jpeg')])
def test_bad_files(settings, provider, content, mime):
    with TestClient(create_app(settings, provider)) as client:
        response = client.post('/api/analyze', files={'image': ('fake.png',content,mime)})
    assert response.status_code == 422 and provider.calls == []


def test_mime_mismatch_rejected(settings, provider, image_bytes):
    with TestClient(create_app(settings, provider)) as client:
        response = client.post('/api/analyze', files={'image': ('fake.jpg',image_bytes,'image/jpeg')})
    assert response.status_code == 422


def test_size_and_pixel_limits(settings, provider, image_bytes):
    settings.max_upload_mb = 1
    settings.max_image_pixels = 100
    with TestClient(create_app(settings, provider)) as client:
        assert upload(client, image_bytes).status_code == 422
        assert upload(client, b'x' * (2 * 1024 * 1024)).status_code == 413
    assert provider.calls == []


def test_token_and_rate_limit(settings, provider, image_bytes):
    settings.service_token = 'unit-test-token'
    settings.rate_limit_per_minute = 1
    with TestClient(create_app(settings, provider)) as client:
        assert upload(client, image_bytes).status_code == 401
        client.headers['Authorization'] = 'Bearer unit-test-token'
        assert upload(client, image_bytes).status_code == 200
        blocked = upload(client, image_bytes)
        assert blocked.status_code == 429
        assert blocked.headers['Retry-After'] == '60'


def test_cross_origin_paid_requests_blocked(settings, provider, image_bytes):
    with TestClient(create_app(settings, provider)) as client:
        client.headers['Origin'] = 'https://unrelated.example'
        response = upload(client, image_bytes)
    assert response.status_code == 403 and provider.calls == []


def test_call_budget(settings, provider, image_bytes):
    settings.max_provider_calls = 2
    with TestClient(create_app(settings, provider)) as client:
        data = upload(client, image_bytes, ocr='on').json()
    assert data['provider_calls'] == 2
    assert provider.calls == ['vision', 'synthesis']
    assert data['sources'] == []


def test_invented_urls_and_source_ids_dropped(settings, provider, image_bytes):
    provider.draft.description = 'Источник https://imaginary.invalid/fake'
    provider.draft.source_ids = ['invented']
    provider.draft.facts[0].source_ids = ['invented']
    provider.draft.confidence = 'high'
    with TestClient(create_app(settings, provider)) as client:
        data = upload(client, image_bytes).json()
    assert 'imaginary.invalid' not in data['description']
    assert data['sources'] == [] and data['source_ids'] == []
    assert data['facts'][0]['basis'] == 'hypothesis'
    assert data['confidence'] != 'high'


def test_html_is_data_and_security_headers_present(settings, provider):
    with TestClient(create_app(settings, provider)) as client:
        page = client.get('/')
        assert page.status_code == 200
        assert "script-src 'self'" in page.headers['Content-Security-Policy']
        assert page.headers['X-Content-Type-Options'] == 'nosniff'
        assert client.get('/static/app.js').status_code == 200
        assert client.get('/openapi.json').json()['paths']['/api/analyze']['post']['requestBody']


def test_total_timeout(settings, provider, image_bytes):
    original = provider.observe
    async def slow(image, budget):
        await asyncio.sleep(.2)
        return await original(image, budget)
    provider.observe = slow
    settings.request_timeout_seconds = .02
    with TestClient(create_app(settings, provider)) as client:
        response = upload(client, image_bytes)
    assert response.status_code == 504
    assert response.json()['error']['code'] == 'request_timeout'


def test_concurrent_duplicate_coalesced(settings, provider, image_bytes):
    original = provider.observe
    async def slow(image, budget):
        await asyncio.sleep(.05)
        return await original(image, budget)
    provider.observe = slow
    app = create_app(settings, provider)
    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                return await asyncio.gather(*(client.post('/api/analyze', files={
                    'image': ('sample.png',image_bytes,'image/png')}) for _ in range(2)))
    responses = asyncio.run(run())
    assert all(r.status_code == 200 for r in responses)
    assert provider.calls.count('vision') == 1
    assert sorted(r.json()['cache_hit'] for r in responses) == [False, True]


def test_queue_saturation(settings, provider, image_bytes):
    settings.max_concurrency = 1
    settings.max_queue_wait_seconds = .01
    original = provider.observe
    async def slow(image, budget):
        await asyncio.sleep(.08)
        return await original(image, budget)
    provider.observe = slow
    app = create_app(settings, provider)
    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                return await asyncio.gather(*(client.post('/api/analyze',files={
                    'image': ('sample.png',image_bytes,'image/png')}) for _ in range(2)))
    responses = asyncio.run(run())
    assert sorted(r.status_code for r in responses) == [200, 503]
