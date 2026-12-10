import asyncio
import json

import httpx
import pytest

from app.config import Settings
from app.images import prepare_image
from app.main import create_app
from app.models import Observation
from app.providers import CallBudget, ProviderError, YandexProvider, parse_model_json


def test_native_vision_request_matches_multimodal_chat_contract(settings, provider, image_bytes):
    settings.vision_api = 'chat_completions'
    settings.response_format = 'json_object'
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        assert request.url.path == '/v1/chat/completions'
        assert request.headers['Authorization'] == 'Api-Key test-only-key'
        assert body['messages'][0]['role'] == 'system'
        assert 'на русском языке' in body['messages'][0]['content']
        assert '"title"' in body['messages'][0]['content']
        assert '"properties"' not in body['messages'][0]['content']
        parts = body['messages'][1]['content']
        assert parts[0]['type'] == 'text'
        assert parts[1]['type'] == 'image_url'
        assert parts[1]['image_url']['url'].startswith('data:image/jpeg;base64,')
        assert body['max_tokens'] == 4096
        assert body['response_format'] == {'type': 'json_object'}
        assert 'input' not in body and 'instructions' not in body
        return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{
            'role':'assistant','content':provider.observation.model_dump_json(),
            'reasoning_content':'PRIVATE_REASONING_NOT_AN_ANSWER'}}],
            'usage':{'prompt_tokens':200,'completion_tokens':100,'total_tokens':300}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await YandexProvider(settings,client).observe(
                prepare_image(image_bytes,'image/png',settings),CallBudget(1))

    assert asyncio.run(run()).category == 'vehicle'
    assert len(calls) == 1


@pytest.mark.parametrize('finish,message,expected',[
    ('length',{'content':None},'model_output_limit'),
    ('content_filter',{'content':None},'model_content_filter'),
    ('stop',{'content':None,'refusal':'PRIVATE_REFUSAL'},'model_refusal'),
    ('tool_calls',{'content':None},'model_not_completed'),
])
def test_native_finish_reasons_are_checked_without_retry(settings, image_bytes, finish, message, expected):
    settings.vision_api='chat_completions'
    settings.response_format='json_object'
    def handler(request):
        return httpx.Response(200,json={'choices':[{'finish_reason':finish,'message':message}]})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await YandexProvider(settings,client).observe(prepare_image(image_bytes,'image/png',settings),CallBudget(1))
    with pytest.raises(ProviderError) as error:
        asyncio.run(run())
    assert error.value.code==expected
    assert error.value.details['api']=='chat_completions'
    assert 'PRIVATE' not in str(error.value)+json.dumps(error.value.details)


def test_missing_root_fields_are_logged_as_safe_validation_issues():
    with pytest.raises(ProviderError) as error:
        parse_model_json('{"labels":["PRIVATE_IMAGE_TEXT"]}',Observation)
    issues=error.value.details['validation_issues']
    assert {issue['field'] for issue in issues}=={'title','category','description'}
    assert all(issue['type']=='missing' for issue in issues)
    assert 'PRIVATE' not in str(error.value)+json.dumps(error.value.details)


def test_known_single_wrapper_can_be_normalized_without_inventing_fields(provider):
    text=json.dumps({'observation':provider.observation.model_dump()},ensure_ascii=False)
    assert parse_model_json(text,Observation).category=='vehicle'
    with pytest.raises(ProviderError):
        parse_model_json(json.dumps({'schema':Observation.model_json_schema()}),Observation)
    with pytest.raises(ProviderError):
        parse_model_json('{"observation":{"description":"Только описание"}}',Observation)


def test_default_vision_api_is_direct_chat():
    assert Settings(_env_file=None).vision_api=='chat_completions'


def test_native_person_flow_returns_valid_russian_prose(settings, provider, image_bytes):
    settings.vision_api='chat_completions'
    settings.response_format='json_object'
    observation=provider.observation.model_copy(update={
        'category':'person','contains_people':True,'title':'Человек на фотографии',
        'description':'На фотографии мужчина в синем деловом костюме у стола.',
        'visible_features':['Синий костюм','Белая рубашка'],'visible_text':'',
        'confidence_reason':'Видны одежда и обстановка; личность не определена.'})
    def handler(request):
        assert request.url.path=='/v1/chat/completions'
        return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{
            'content':observation.model_dump_json()}}]})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            app=create_app(settings,YandexProvider(settings,upstream))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                    return await client.post('/api/analyze',files={'image':('sample.png',image_bytes,'image/png')})
    response=asyncio.run(run())
    assert response.status_code==200
    assert response.json()['status']=='success'
    assert 'синем деловом костюме' in response.json()['description']
    assert response.json()['identity_basis']=='not_identified'
