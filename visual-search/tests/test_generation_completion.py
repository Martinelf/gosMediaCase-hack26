import asyncio
import json

import httpx
import pytest

from app.images import prepare_image
from app.main import create_app
from app.models import Observation
from app.providers import CallBudget, ProviderError, YandexProvider, completed_response_json


def message(text, **extra):
    return {'type': 'message', 'content': [{'type': 'output_text', 'text': text}], **extra}


def test_vision_disables_reasoning_and_uses_configured_limit(settings, image_bytes, provider):
    def handler(request):
        data = json.loads(request.content)
        assert data['reasoning'] == {'effort': 'none'}
        assert data['max_output_tokens'] == 4096
        assert data['background'] is False
        return httpx.Response(200, json={'status': 'completed', 'output': [
            message(provider.observation.model_dump_json())]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            p = YandexProvider(settings, client)
            return await p.observe(prepare_image(image_bytes, 'image/png', settings), CallBudget(1))

    assert asyncio.run(run()).category == 'vehicle'


def test_synthesis_has_separate_limit_and_optional_reasoning(settings, provider):
    settings.vision_max_output_tokens = 4096
    settings.answer_max_output_tokens = 8192
    settings.answer_reasoning_effort = 'default'

    def handler(request):
        data = json.loads(request.content)
        assert data['max_output_tokens'] == 8192
        assert 'reasoning' not in data
        generated = provider.draft.model_dump()
        generated['attributes'] = []
        return httpx.Response(200, json={'status': 'completed', 'output': [
            message(json.dumps(generated, ensure_ascii=False))]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await YandexProvider(settings, client).synthesize({}, CallBudget(1))

    assert asyncio.run(run()).category == 'vehicle'


def test_output_limit_is_explained_without_leaking_private_content():
    raw = {'status': 'incomplete', 'incomplete_details': {'reason': 'max_output_tokens'},
           'output': [message('{"private":"PRIVATE_IMAGE_TEXT"')],
           'usage': {'input_tokens': 500, 'output_tokens': 4096, 'total_tokens': 4596,
                     'output_tokens_details': {'reasoning_tokens': 4000, 'private': 'PRIVATE_USAGE'}}}
    with pytest.raises(ProviderError) as error:
        completed_response_json(raw, Observation, 'vision', 4096)
    exc = error.value
    assert exc.code == 'model_output_limit'
    assert exc.details['stage'] == 'vision'
    assert exc.details['incomplete_reason'] == 'max_output_tokens'
    assert exc.details['usage']['reasoning_tokens'] == 4000
    assert '4096' in exc.message
    assert 'PRIVATE' not in str(exc) + json.dumps(exc.details)


def test_truncated_status_is_not_accepted_even_if_json_is_valid(provider):
    raw = {'status': 'incomplete', 'incomplete_details': {'reason': 'max_output_tokens'},
           'output': [message(provider.observation.model_dump_json())]}
    with pytest.raises(ProviderError, match='лимит'):
        completed_response_json(raw, Observation, 'vision', 4096)


@pytest.mark.parametrize('status,extra,code,http_status', [
    ('incomplete', {'incomplete_details': {'reason': 'content_filter'}}, 'model_content_filter', 422),
    ('incomplete', {'incomplete_details': None}, 'incomplete_model_output', 502),
    ('failed', {'error': {'code': 'rate_limit_exceeded'}}, 'provider_rate_limit', 503),
    ('failed', {'error': {'code': 'context_length_exceeded'}}, 'model_context_limit', 422),
    ('failed', {'error': {'code': 'permission_denied'}}, 'provider_access_denied', 503),
    ('failed', {'error': {'code': 'model_call_error'}}, 'model_generation_failed', 503),
    ('failed', {'error': {'code': 'invalid_prompt'}}, 'provider_configuration', 503),
    ('queued', {}, 'model_not_completed', 502),
    ('in_progress', {}, 'model_not_completed', 502),
    ('cancelled', {}, 'model_not_completed', 502),
    (None, {}, 'invalid_provider_response', 502),
    (['malformed'], {}, 'invalid_provider_response', 502),
])
def test_response_states_are_distinguished(status, extra, code, http_status):
    raw = {'status': status, 'output': [], **extra}
    with pytest.raises(ProviderError) as error:
        completed_response_json(raw, Observation, 'vision', 4096)
    assert error.value.code == code
    assert error.value.status == http_status


def test_failed_response_does_not_expose_raw_provider_error():
    raw = {'status': 'failed', 'error': {'code': 'PRIVATE_CODE', 'message': 'PRIVATE_API_KEY'},
           'usage': {'input_tokens': 'PRIVATE_TOKEN_STRING', 'output_tokens': True}}
    with pytest.raises(ProviderError) as error:
        completed_response_json(raw, Observation, 'vision', 4096)
    assert error.value.details['provider_error_code'] == 'other'
    assert error.value.details['usage'] == {}
    assert 'PRIVATE' not in str(error.value) + json.dumps(error.value.details)


def test_parse_final_message_without_concatenating_commentary(provider):
    raw = {'status': 'completed', 'output': [
        {'type': 'reasoning', 'summary': [{'text': 'PRIVATE_REASONING'}]},
        message('Сейчас я рассмотрю фотографию.', phase='commentary'),
        message(provider.observation.model_dump_json(), phase='final_answer', status='completed')]}
    assert completed_response_json(raw, Observation, 'vision', 4096).category == 'vehicle'


def test_only_last_message_is_used(provider):
    raw = {'status': 'completed', 'output': [message('Служебное вступление.'),
           message(provider.observation.model_dump_json())]}
    assert completed_response_json(raw, Observation, 'vision', 4096).category == 'vehicle'


def test_explicit_refusal_is_distinguished():
    raw = {'status': 'completed', 'output': [
        {'type': 'message', 'content': [{'type': 'refusal', 'refusal': 'PRIVATE_REFUSAL_TEXT'}]}]}
    with pytest.raises(ProviderError) as error:
        completed_response_json(raw, Observation, 'vision', 4096)
    assert error.value.code == 'model_refusal'
    assert 'PRIVATE' not in str(error.value)


@pytest.mark.parametrize('output', [None, [], [None], [message('only commentary', phase='commentary')],
                                    [message('unfinished', status='incomplete')]])
def test_missing_or_unfinished_final_message_rejected(output):
    with pytest.raises(ProviderError) as error:
        completed_response_json({'status': 'completed', 'output': output}, Observation, 'vision', 4096)
    assert error.value.code == 'invalid_model_output'


def test_api_returns_safe_diagnostics_and_does_not_retry_incomplete(settings, image_bytes):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={'status': 'incomplete',
            'incomplete_details': {'reason': 'max_output_tokens'},
            'usage': {'output_tokens': 4096, 'output_tokens_details': {'reasoning_tokens': 4000}},
            'output': [message('PRIVATE_TRUNCATED_IMAGE_TEXT')]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            app = create_app(settings, YandexProvider(settings, upstream))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                    return await client.post('/api/analyze',files={
                        'image': ('sample.png',image_bytes,'image/png')})

    response = asyncio.run(run())
    assert response.status_code == 200
    data = response.json()
    assert data['response_format'] == 'text'
    assert data['model_responses'][0]['error_code'] == 'model_output_limit'
    assert data['model_responses'][0]['text'] == 'PRIVATE_TRUNCATED_IMAGE_TEXT'
    assert 'PRIVATE_TRUNCATED_IMAGE_TEXT' not in settings.log_file.read_text(encoding='utf-8')
    assert len(calls) == 1
