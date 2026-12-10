import asyncio
import base64
import json

import httpx
import pytest

from app.config import Settings
from app.logging_config import configure_logging
from app.main import create_app
from app.providers import CallBudget, ProviderError, YandexProvider


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]


def test_large_debug_defaults_are_available():
    s=Settings(_env_file=None)
    assert s.provider_connect_timeout_seconds==300
    assert s.provider_timeout_seconds==3600
    assert s.request_timeout_seconds==14400
    assert s.max_provider_calls==100000
    assert s.rate_limit_per_minute==1000000
    assert s.vision_max_output_tokens==s.answer_max_output_tokens==32768
    assert s.max_upload_mb==100


def test_five_tools_and_tokens_are_counted_once_and_cache_costs_zero(settings, provider, image_bytes):
    def handler(request):
        path=request.url.path
        body=json.loads(request.content)
        if path.endswith('/responses'):
            vision=body['text']['format']['name']=='Observation'
            value=provider.observation.model_dump() if vision else provider.draft.model_dump()
            if not vision:
                value['attributes']=[]
            return httpx.Response(200,json={'status':'completed','output':[
                {'type':'message','content':[{'type':'output_text','text':json.dumps(value,ensure_ascii=False)}]}],
                'usage':{'input_tokens':100 if vision else 200,'output_tokens':30 if vision else 50,
                         'total_tokens':130 if vision else 250,
                         'output_tokens_details':{'reasoning_tokens':10 if vision else 0}}})
        if path.endswith('/recognizeText'):
            return httpx.Response(200,json={'textAnnotation':{'fullText':'VW'}})
        if path.endswith('/web/search'):
            return httpx.Response(200,json={'rawData':base64.b64encode(b'<yandexsearch><response/></yandexsearch>').decode()})
        assert path.endswith('/search_by_image')
        return httpx.Response(200,json={'images':[]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            app=create_app(settings,YandexProvider(settings,upstream))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                    responses=[]
                    for _ in range(2):
                        responses.append(await client.post('/api/analyze',files={
                            'image':('sample.png',image_bytes,'image/png')},data={'ocr':'on'}))
                    return responses

    first,cached=asyncio.run(run())
    assert first.status_code==cached.status_code==200
    assert cached.json()['cache_hit'] is True
    logs=rows(settings.log_file)
    calls=[r for r in logs if r['event']=='yandex.api_usage']
    assert len(calls)==5
    assert {r['operation'] for r in calls}=={'vision','synthesis','ocr','web_search','reverse_image_search'}
    assert all(r['outcome']=='completed' for r in calls)
    summary=next(r for r in logs if r['event']=='yandex.usage_summary' and r['request_id']==first.json()['request_id'])
    assert summary['recorded_api_calls']==summary['provider_calls']==5
    assert summary['tokens']=={'input_tokens':300,'output_tokens':80,'total_tokens':380,'reasoning_tokens':10}
    assert summary['calls_without_token_usage']==3
    assert calls[-1]['lifetime']['api_calls']==5
    assert calls[-1]['lifetime']['tokens']['total_tokens']==380
    cache_summary=next(r for r in logs if r['event']=='yandex.usage_summary' and r['request_id']==cached.json()['request_id'])
    assert cache_summary['provider_calls']==0 and cache_summary['operations']=={}


def test_connect_timeout_is_distinguished_counted_and_not_retried(settings):
    settings.provider_connect_timeout_seconds=300
    settings.provider_timeout_seconds=3600
    configure_logging(settings)
    budget=CallBudget(100000)
    seen=[]
    def handler(request):
        seen.append(request)
        assert request.extensions['timeout']=={'connect':300,'read':3600,'write':3600,'pool':300}
        raise httpx.ConnectTimeout('PRIVATE_TRANSPORT_TEXT',request=request)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await YandexProvider(settings,client).web_search('PRIVATE_QUERY',budget)
    with pytest.raises(ProviderError) as error:
        asyncio.run(run())
    assert error.value.details['timeout_phase']=='connect'
    assert error.value.details['exception_type']=='ConnectTimeout'
    assert len(seen)==budget.used==1
    assert budget.summary()['operations']['web_search']['outcomes']=={'timeout':1}
    usage=next(r for r in rows(settings.log_file) if r['event']=='yandex.api_usage')
    assert usage['outcome']=='timeout' and usage['usage_reported'] is False
    assert 'PRIVATE_QUERY' not in settings.log_file.read_text(encoding='utf-8')


def test_http_error_and_provider_failed_200_are_separate_outcomes(settings):
    configure_logging(settings)
    budget=CallBudget(2)
    def handler(request):
        if request.url.path.endswith('/web/search'):
            return httpx.Response(403,json={'message':'Permission denied'})
        return httpx.Response(200,json={'status':'failed','error':{'code':'invalid_prompt'},
                                       'usage':{'input_tokens':0,'output_tokens':0,'total_tokens':0}})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            p=YandexProvider(settings,client)
            try: await p.web_search('test',budget)
            except ProviderError: pass
            await p.post('https://ai.api.cloud.yandex.net/v1/responses',{},budget,operation='vision')
    asyncio.run(run())
    summary=budget.summary()
    assert summary['recorded_api_calls']==2
    assert summary['operations']['web_search']['outcomes']=={'http_error':1}
    assert summary['operations']['vision']['outcomes']=={'provider_failed':1}
    assert summary['tokens']['total_tokens']==0


def test_cancelled_call_is_recorded(settings):
    configure_logging(settings)
    budget=CallBudget(1)
    async def run():
        entered=asyncio.Event()
        async def handler(request):
            entered.set()
            await asyncio.Event().wait()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            task=asyncio.create_task(YandexProvider(settings,client).web_search('test',budget))
            await entered.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    asyncio.run(run())
    assert budget.summary()['operations']['web_search']['outcomes']=={'cancelled':1}
    assert next(r for r in rows(settings.log_file) if r['event']=='yandex.api_usage')['outcome']=='cancelled'


def test_usage_summary_survives_overall_request_timeout(settings, image_bytes):
    settings.request_timeout_seconds=.02
    async def handler(request):
        await asyncio.Event().wait()
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            app=create_app(settings,YandexProvider(settings,upstream))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                    return await client.post('/api/analyze',files={'image':('sample.png',image_bytes,'image/png')})
    response=asyncio.run(run())
    assert response.status_code==504
    assert response.json()['error']['code']=='request_timeout'
    summary=next(r for r in rows(settings.log_file) if r['event']=='yandex.usage_summary')
    assert summary['recorded_api_calls']==1
    assert summary['operations']['vision']['outcomes']=={'cancelled':1}
    assert summary['tokens']=={}
