import json
import httpx
import pytest
from ai_service.app.config import Settings
from ai_service.app.llm.client import GigaChatClient
from ai_service.app.llm.semantic import SemanticResult
from ai_service.app.utils.files import ProcessingError


def test_cloud_disabled_does_not_send(tmp_path):
    client=GigaChatClient(Settings(cache_root=tmp_path,allow_cloud=False,gigachat_credentials='fake'))
    assert not client.available
    with pytest.raises(ProcessingError,match='не настроен'):
        client.generate('media',{},SemanticResult)


def fake_http(monkeypatch,content,finish_reason='stop'):
    requests=[]
    class Client:
        def __init__(self,**kwargs):
            assert kwargs['trust_env'] is False
            assert kwargs['verify'] is not False
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def post(self,url,**kwargs):
            requests.append((url,kwargs))
            return httpx.Response(200,request=httpx.Request('POST',url),json={
                'choices':[{'finish_reason':finish_reason,'message':{'content':content}}]})
    monkeypatch.setattr('ai_service.app.llm.client.httpx.Client',Client)
    return requests


def test_validated_json_and_prompt_sensitive_cache(tmp_path,monkeypatch):
    calls=fake_http(monkeypatch,json.dumps({'summary':'test','assessments':[]}))
    client=GigaChatClient(Settings(cache_root=tmp_path,allow_cloud=True,gigachat_token='fake'))
    assert client.generate('media',{'transcript':'x'},SemanticResult).summary=='test'
    client.generate('media',{'transcript':'x'},SemanticResult)
    assert len(calls)==1
    client.settings.gigachat_model='changed'
    client.generate('media',{'transcript':'x'},SemanticResult)
    assert len(calls)==2


@pytest.mark.parametrize('content,reason',[('not json','stop'),('{"invented":1}','stop'),('{}','length')])
def test_bad_model_responses_are_not_passed(tmp_path,monkeypatch,content,reason):
    fake_http(monkeypatch,content,reason)
    client=GigaChatClient(Settings(cache_root=tmp_path,allow_cloud=True,gigachat_token='fake'))
    with pytest.raises(ProcessingError): client.generate('media',{},SemanticResult)


def test_oauth_token_refresh(tmp_path,monkeypatch):
    calls=[]
    class Client:
        def __init__(self,**kwargs): pass
        def __enter__(self): return self
        def __exit__(self,*args): pass
        def post(self,url,**kwargs):
            calls.append(url)
            if url.endswith('/oauth'):
                return httpx.Response(200,request=httpx.Request('POST',url),json={'access_token':'temporary','expires_at':9999999999999})
            return httpx.Response(200,request=httpx.Request('POST',url),json={'choices':[{'finish_reason':'stop','message':{'content':'{}'}}]})
    monkeypatch.setattr('ai_service.app.llm.client.httpx.Client',Client)
    client=GigaChatClient(Settings(cache_root=tmp_path,allow_cloud=True,gigachat_credentials='fake',gigachat_token=''))
    client.generate('media',{'x':1},SemanticResult)
    client.generate('media',{'x':2},SemanticResult)
    assert sum(url.endswith('/oauth') for url in calls)==1
