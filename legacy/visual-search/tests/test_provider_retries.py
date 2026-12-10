import asyncio
import json
from collections import Counter

import httpx
import pytest

from app.config import Settings
from app.images import prepare_image
from app.logging_config import configure_logging
from app.main import create_app
from app.providers import CallBudget, ProviderError, YandexProvider
from app.video_media import Frame, Interval, VideoInfo


@pytest.fixture
def retries(settings,monkeypatch):
    settings.provider_connect_retries=3
    settings.provider_retry_base_delay_seconds=2
    configure_logging(settings)
    waits=[]
    async def wait(self,delay):
        waits.append(delay)
        await asyncio.sleep(0)
    monkeypatch.setattr(YandexProvider,'_wait_before_retry',wait)
    return waits


@pytest.mark.parametrize('error_class',[httpx.ConnectError,httpx.ConnectTimeout])
def test_three_connection_retries_then_success_count_every_attempt(settings,retries,error_class):
    calls=[];budget=CallBudget(100)
    def handler(request):
        calls.append(request)
        if len(calls)<=3:raise error_class('connection unavailable',request=request)
        return httpx.Response(200,json={'status':'completed','usage':{'input_tokens':5,'output_tokens':7,'total_tokens':12}})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await YandexProvider(settings,client).post('https://api.example/v1/responses',{},budget,operation='video_segment')
    assert asyncio.run(run())['status']=='completed'
    assert len(calls)==budget.used==4 and retries==[2,4,8]
    assert [c['attempt'] for c in budget.calls]==[1,2,3,4]
    assert budget.summary()['tokens']['total_tokens']==12
    assert budget.summary()['calls_without_token_usage']==3
    rows=[json.loads(line) for line in settings.log_file.read_text(encoding='utf-8').splitlines()]
    assert len([r for r in rows if r['event']=='yandex.api_usage'])==4
    scheduled=[r for r in rows if r['event']=='provider.retry_scheduled']
    assert [r['next_attempt'] for r in scheduled]==[2,3,4]
    assert all(r['operation']=='video_segment' for r in scheduled)


def test_retry_limit_returns_last_error_after_four_total_calls(settings,retries):
    budget=CallBudget(100)
    def handler(request):raise httpx.ConnectError('no TLS',request=request)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await YandexProvider(settings,client).web_search('PRIVATE_QUERY',budget)
    with pytest.raises(ProviderError) as error:asyncio.run(run())
    assert error.value.details['attempts']==4
    assert error.value.details['retry_stop_reason']=='attempt_limit'
    assert budget.used==4 and retries==[2,4,8]
    assert 'PRIVATE_QUERY' not in settings.log_file.read_text(encoding='utf-8')


def test_call_budget_stops_retries_without_extra_wait(settings,retries):
    budget=CallBudget(2)
    def handler(request):raise httpx.ConnectError('no TLS',request=request)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await YandexProvider(settings,client).post('https://api.example/v1/responses',{},budget)
    with pytest.raises(ProviderError) as error:asyncio.run(run())
    assert error.value.details['retry_stop_reason']=='call_budget'
    assert budget.used==2 and retries==[2]


@pytest.mark.parametrize('error_class',[httpx.ReadTimeout,httpx.WriteTimeout,httpx.PoolTimeout,
    httpx.ReadError,httpx.WriteError,httpx.RemoteProtocolError,httpx.ProxyError])
def test_failures_after_connection_are_never_retried(settings,retries,error_class):
    budget=CallBudget(100)
    def handler(request):raise error_class('transport failed',request=request)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await YandexProvider(settings,client).post('https://api.example/v1/responses',{},budget)
    with pytest.raises(ProviderError):asyncio.run(run())
    assert budget.used==1 and retries==[]


@pytest.mark.parametrize('status',[400,401,403,429,500,503])
def test_http_errors_are_not_retried(settings,retries,status):
    budget=CallBudget(100)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(status,json={'message':'error'}))) as client:
            await YandexProvider(settings,client).post('https://api.example/v1/responses',{},budget)
    with pytest.raises(ProviderError):asyncio.run(run())
    assert budget.used==1 and retries==[]


def test_invalid_model_json_and_successful_generation_are_not_retried(settings,retries,image_bytes):
    settings.vision_api='chat_completions'
    budget=CallBudget(100)
    def handler(request):
        return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':'{"title":"wrong shape"}'}}]})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            image=prepare_image(image_bytes,'image/png',settings)
            await YandexProvider(settings,client).describe_video([(0,image)],0,5,budget)
    with pytest.raises(ProviderError) as error:asyncio.run(run())
    assert error.value.code=='invalid_model_output'
    assert error.value.raw_response=='{"title":"wrong shape"}'
    assert budget.used==1 and retries==[]


def test_cancellation_during_backoff_stops_before_next_attempt(settings,retries,monkeypatch):
    budget=CallBudget(100)
    async def run():
        entered=asyncio.Event()
        async def wait(self,delay):entered.set();await asyncio.Event().wait()
        monkeypatch.setattr(YandexProvider,'_wait_before_retry',wait)
        def handler(request):raise httpx.ConnectError('no TLS',request=request)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            task=asyncio.create_task(YandexProvider(settings,client).post('https://api.example/v1/responses',{},budget))
            await entered.wait();task.cancel()
            with pytest.raises(asyncio.CancelledError):await task
    asyncio.run(run())
    assert budget.used==1


def test_video_recovers_only_failed_interval_and_counts_retries(settings,retries,monkeypatch,tmp_path,image_bytes):
    path=tmp_path/'frame.jpg';path.write_bytes(prepare_image(image_bytes,'image/png',settings).data)
    async def prepare(*args):
        return VideoInfo(40,160,120,0),[],[
            Interval(0,20,[Frame(1,path),Frame(18,path)]),Interval(20,40,[Frame(21,path),Frame(38,path)])]
    monkeypatch.setattr('app.video_service.prepare_video',prepare)
    monkeypatch.setattr('app.video_api.media_ready',lambda settings:True)
    settings.vision_api='chat_completions'
    seen=Counter()
    def handler(request):
        body=json.loads(request.content)
        first=body['messages'][1]['content'][0]['text']
        interval=0 if '0.000–20.000' in first else 1
        seen[interval]+=1
        if interval==0 and seen[0]<=2:raise httpx.ConnectError('intermittent TLS failure',request=request)
        return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{
            'content':json.dumps({'description':'В кадре помещение и предметы. Обстановка между снимками почти не меняется.'})}}],
            'usage':{'prompt_tokens':10,'completion_tokens':5,'total_tokens':15}})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            app=create_app(settings,YandexProvider(settings,upstream))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                    response=await client.post('/api/videos',content=b'data',headers={'Content-Type':'video/mp4'})
                    job=app.state.video_jobs.jobs[response.json()['job_id']]
                    await job.task
                    return (await client.get('/api/videos/'+job.id)).json()
    data=asyncio.run(run())
    assert data['status']=='completed'
    assert seen=={0:3,1:1}
    assert data['result']['provider_calls']==4
    assert data['result']['usage']['tokens']['total_tokens']==30
    assert [s['start_seconds'] for s in data['result']['segments']]==[0,20]
    assert retries==[2,4]


def test_default_is_three_additional_attempts():
    settings=Settings(_env_file=None)
    assert settings.provider_connect_retries==3 and settings.provider_retry_base_delay_seconds==2


@pytest.mark.parametrize('error_class',[httpx.ConnectError,httpx.ConnectTimeout])
def test_response_already_started_must_not_be_retried(settings,retries,error_class):
    budget=CallBudget(100)
    class BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{'
            raise error_class('connection-class exception after headers')
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,stream=BrokenStream()))) as client:
            await YandexProvider(settings,client).post('https://api.example/v1/responses',{},budget)
    with pytest.raises(ProviderError) as error:asyncio.run(run())
    assert error.value.details['http_status']==200
    assert budget.used==1 and retries==[]
