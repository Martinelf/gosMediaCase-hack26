import asyncio
import json

import httpx
import pytest

from app.main import create_app
from app.providers import YandexProvider, response_output_text


def run_request(settings, image_bytes, handler):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            app = create_app(settings, YandexProvider(settings, upstream))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                    return await client.post('/api/analyze', files={
                        'image': ('sample.png', image_bytes, 'image/png')}, data={'search': 'off', 'ocr': 'off'})
    return asyncio.run(run())


def response(api, text, finish='stop'):
    if api == 'chat_completions':
        return httpx.Response(200, json={'choices': [{'finish_reason': finish, 'message': {'content': text}}],
            'usage': {'prompt_tokens': 10, 'completion_tokens': 20, 'total_tokens': 30}})
    return httpx.Response(200, json={'status': 'completed', 'output': [
        {'type': 'message', 'content': [{'type': 'output_text', 'text': text}]}],
        'usage': {'input_tokens': 10, 'output_tokens': 20, 'total_tokens': 30}})


@pytest.mark.parametrize('api', ['responses', 'chat_completions'])
@pytest.mark.parametrize('text', [
    '{"category":"animal","description":"На снимке кот."}',
    'PRIVATE_MODEL_TEXT <script>alert(1)</script>\n' + 'Полное описание. ' * 1000,
    '{"title":"Незавершённый JSON',
], ids=['missing-title', 'long-plain-text', 'truncated-json'])
def test_invalid_format_returns_entire_message_without_more_calls_or_log_content(settings, image_bytes, api, text):
    settings.vision_api = api
    calls = []
    def handler(request):
        calls.append(request)
        return response(api, text)
    result = run_request(settings, image_bytes, handler)
    assert result.status_code == 200
    data = result.json()
    assert data['status'] == 'partial' and data['response_format'] == 'text'
    assert data['model_responses'] == [{'stage': 'vision', 'text': text, 'error_code': 'invalid_model_output'}]
    assert data['sources'] == [] and data['confidence'] == 'low'
    assert data['provider_calls'] == len(calls) == 1
    assert text not in settings.log_file.read_text(encoding='utf-8')


@pytest.mark.parametrize('api', ['responses', 'chat_completions'])
def test_invalid_synthesis_preserves_both_full_messages(settings, image_bytes, provider, api):
    settings.vision_api = settings.answer_api = api
    observation = provider.observation.model_dump_json()
    final = 'PRIVATE_FINAL_RESPONSE\nОтвет модели без JSON.'
    calls = []
    def handler(request):
        calls.append(request)
        return response(api, observation if len(calls) == 1 else final)
    result = run_request(settings, image_bytes, handler)
    data = result.json()
    assert result.status_code == 200 and data['response_format'] == 'text'
    assert [item['text'] for item in data['model_responses']] == [observation, final]
    assert data['model_responses'][-1]['stage'] == 'synthesis'
    assert data['provider_calls'] == len(calls) == 2
    assert final not in settings.log_file.read_text(encoding='utf-8')


def test_successful_structured_answer_also_keeps_full_text(settings, image_bytes, provider):
    settings.response_format = 'json_object'
    texts = [provider.observation.model_dump_json(), provider.draft.model_dump_json()]
    calls = []
    def handler(request):
        calls.append(request)
        return response('responses', texts[len(calls)-1])
    result = run_request(settings, image_bytes, handler)
    assert result.status_code == 200
    data = result.json()
    assert data['response_format'] == 'structured'
    assert [item['text'] for item in data['model_responses']] == texts


def test_response_extraction_excludes_reasoning_and_commentary():
    assert response_output_text({'output': [
        {'type': 'reasoning', 'text': 'PRIVATE_REASONING'},
        {'type': 'message', 'phase': 'commentary', 'content': [{'type': 'output_text', 'text': 'PRIVATE_COMMENTARY'}]},
        {'type': 'message', 'content': [{'type': 'output_text', 'text': 'Ответ'},
                                      {'type': 'output_text', 'text': 'Целиком'}]},
    ]}) == 'Ответ\nЦеликом'


def test_native_truncated_text_is_visible(settings, image_bytes):
    settings.vision_api = 'chat_completions'
    result = run_request(settings, image_bytes, lambda request: response('chat_completions', 'Часть ответа', 'length'))
    assert result.status_code == 200
    assert result.json()['model_responses'][0] == {
        'stage': 'vision', 'text': 'Часть ответа', 'error_code': 'model_output_limit'}
