import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError

from app.generation_schema import GeneratedDraftAnswer, generation_model, strict_json_schema
from app.main import create_app
from app.models import DraftAnswer, Observation
from app.providers import CallBudget, YandexProvider


def assert_provider_schema_contract(schema):
    """Independent upstream contract: all object keys are required, no open maps/defaults."""
    stack = [schema]
    objects = 0
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            assert 'default' not in value
            if value.get('type') == 'object':
                objects += 1
                assert isinstance(value.get('properties'), dict)
                assert set(value.get('required', [])) == set(value['properties'])
                assert value.get('additionalProperties') is False
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
    return objects


@pytest.mark.parametrize('model', [Observation, DraftAnswer])
def test_every_generation_field_is_required_and_nested_objects_are_closed(model):
    schema = strict_json_schema(generation_model(model))
    object_count = assert_provider_schema_contract(schema)
    if model is Observation:
        assert 'visible_text' in schema['required']
        assert 'contains_people' in schema['required']
    else:
        assert object_count >= 3  # Root answer, attributes and source-backed facts.
        assert schema['properties']['attributes']['type'] == 'array'
        assert 'source_ids' in schema['$defs']['Fact']['required']


def test_reproduces_legacy_optional_field_rejection():
    with pytest.raises(AssertionError):
        assert_provider_schema_contract(Observation.model_json_schema())
    assert_provider_schema_contract(strict_json_schema(Observation))


def test_does_not_mutate_public_schema_or_silently_erase_attribute_map():
    before = DraftAnswer.model_json_schema()
    strict_json_schema(GeneratedDraftAnswer)
    assert DraftAnswer.model_json_schema() == before
    assert before['properties']['attributes']['additionalProperties'] == {'type': 'string'}
    with pytest.raises(ValueError, match='name/value'):
        strict_json_schema(DraftAnswer)


def test_generated_attributes_roundtrip_to_public_dict(provider):
    data = provider.draft.model_dump()
    data['attributes'] = [{'name': 'Марка', 'value': 'Volkswagen'}, {'name': 'Цвет', 'value': 'белый'}]
    public = GeneratedDraftAnswer.model_validate(data).to_public()
    assert public.attributes == {'Марка': 'Volkswagen', 'Цвет': 'белый'}
    data['attributes'].append({'name': 'Марка', 'value': 'Другая марка'})
    with pytest.raises(ValidationError):
        GeneratedDraftAnswer.model_validate(data)


def test_full_api_passes_upstream_schema_validation_and_preserves_public_attributes(settings, provider, image_bytes):
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        format_ = body['text']['format']
        assert format_['strict'] is True
        try:
            assert_provider_schema_contract(format_['schema'])
        except AssertionError:
            return httpx.Response(200, json={'status': 'failed', 'error': {
                'code': 'invalid_prompt',
                'message': "Invalid JSON Schema: all fields must be required, 'visible_text' is optional"}})
        if format_['name'] == 'Observation':
            value = provider.observation.model_dump()
        else:
            value = provider.draft.model_dump()
            value['attributes'] = [{'name': 'Марка', 'value': 'Volkswagen'}]
        # Prompt and text.format must describe the very same representation.
        prompt_schema = json.loads(body['instructions'].split('\nJSON schema:\n')[-1])
        assert prompt_schema == format_['schema']
        return httpx.Response(200, json={'status': 'completed', 'output': [
            {'type': 'message', 'content': [{'type': 'output_text', 'text': json.dumps(value, ensure_ascii=False)}]}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            app = create_app(settings, YandexProvider(settings, upstream))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                    return await client.post('/api/analyze',files={
                        'image': ('sample.png',image_bytes,'image/png')},data={'search':'off','ocr':'off'})

    response = asyncio.run(run())
    assert response.status_code == 200
    assert response.json()['status'] == 'success'
    assert response.json()['attributes'] == {'Марка': 'Volkswagen'}
    assert len(calls) == 2


@pytest.mark.parametrize('mode', ['json_object', 'prompt'])
def test_other_output_modes_still_use_public_attribute_dict(settings, provider, mode):
    settings.response_format = mode

    def handler(request):
        body = json.loads(request.content)
        if mode == 'json_object':
            assert body['text']['format'] == {'type': 'json_object'}
        else:
            assert 'text' not in body
        value = provider.draft.model_dump()
        value['attributes'] = {'Марка': 'Volkswagen'}
        return httpx.Response(200,json={'status':'completed','output':[
            {'type':'message','content':[{'type':'output_text','text':json.dumps(value,ensure_ascii=False)}]}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await YandexProvider(settings,client).synthesize({},CallBudget(1))

    assert asyncio.run(run()).attributes == {'Марка':'Volkswagen'}
