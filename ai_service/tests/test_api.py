"""Endpoint/schema tests run offline; HTTP tests opt in on a host with sockets."""
import json
import os
from pathlib import Path
import pytest
from pydantic import ValidationError
from ai_service.app.config import Settings
from ai_service.app.main import create_app
from ai_service.app.schemas.contract import (AnalyzeRequest, AnalyzeResponse, DocumentRequest, ExtractResponse,
    CheckDocumentsRequest, CheckDocumentsResponse, HealthResponse)
from ai_service.app.utils.files import storage_path, JsonCache


@pytest.fixture
def app(tmp_path):
    return create_app(Settings(storage_root=tmp_path,cache_root=tmp_path/'cache',asr_enabled=False,allow_cloud=False))


def endpoint(app, path):
    return next(route.endpoint for route in app.routes if route.path==path)


def payload():
    return dict(report_id='1',organization='test',project='test',month=12,year=2026,documents=[])


def test_health_and_readiness(app):
    assert HealthResponse.model_validate(endpoint(app,'/health')().model_dump()).mode=='real'
    ready=endpoint(app,'/ready')()
    assert ready.status_code==503
    assert json.loads(ready.body)['ready'] is False


def test_extract_and_check_contract(app):
    result=endpoint(app,'/extract-criteria')(DocumentRequest(**payload()))
    assert ExtractResponse.model_validate_json(result.model_dump_json()).criteria.material_count is None
    assert result.warnings
    checks=endpoint(app,'/check-documents')(CheckDocumentsRequest(**payload(),criteria=result.criteria))
    assert CheckDocumentsResponse.model_validate_json(checks.model_dump_json()).checks
    assert all(c.status=='review' for c in checks.checks)


def test_corrupt_media_is_explicit_error(app,tmp_path):
    (tmp_path/'bad.mp4').write_bytes(b'bad')
    request=AnalyzeRequest(file_path='bad.mp4',declared_type='news',declared_title='x',criteria={})
    response=endpoint(app,'/analyze-media')(request)
    assert AnalyzeResponse.model_validate_json(response.model_dump_json()).status=='error'
    assert response.transcript==[]


@pytest.mark.parametrize('path',['../x','/etc/passwd','C:/x','a\\b','a//b','./a','a/../b','a:stream',''])
def test_path_traversal_rejected(tmp_path,path):
    with pytest.raises(ValueError): storage_path(tmp_path,path,1000)


def test_missing_file_and_size_limit(tmp_path):
    with pytest.raises(FileNotFoundError): storage_path(tmp_path,'missing.pdf',1000)
    (tmp_path/'a.txt').write_text('12345')
    with pytest.raises(ValueError): storage_path(tmp_path,'a.txt',2)


def test_schema_rejects_unknown_fields_and_nonfinite():
    with pytest.raises(ValidationError): AnalyzeRequest(file_path='a',declared_type='interview',declared_title='x',criteria={})
    with pytest.raises(ValidationError): AnalyzeRequest(file_path='a',declared_type='news',declared_title='x',criteria={},fake=True)
    with pytest.raises(ValidationError): AnalyzeRequest(file_path='a',declared_type='news',declared_title='x',criteria={},min_duration_sec=float('inf'))


def test_openapi_exposes_all_contracts(app):
    schema=app.openapi()
    for path in ['/health','/extract-criteria','/check-documents','/analyze-media','/check-batch','/extract-criteria-details']:
        assert path in schema['paths']
    assert schema['components']['schemas']['AnalyzeResponse']['additionalProperties'] is False


def test_cache_atomic_and_malformed(tmp_path):
    cache=JsonCache(tmp_path)
    key=cache.key({'a':1}); cache.put(key,{'value':'данные'})
    assert cache.get(key)=={'value':'данные'}
    (tmp_path/f'{key}.json').write_text('corrupt')
    assert cache.get(key) is None


@pytest.mark.skipif(os.getenv('AI_HTTP_TESTS')!='1',reason='Set AI_HTTP_TESTS=1 on a host permitting local sockets/event loops')
def test_http_roundtrip(app):
    from fastapi.testclient import TestClient
    with TestClient(app) as client:
        assert client.get('/health').json()['mode']=='real'
        assert client.post('/extract-criteria',json=payload()).status_code==200
        assert client.post('/analyze-media',json={'file_path':'../x','declared_type':'news','declared_title':'x','criteria':{}}).status_code==400
        assert client.post('/analyze-media',json={'file_path':'missing.mp4','declared_type':'news','declared_title':'x','criteria':{}}).status_code==404
        assert client.post('/analyze-media',json={}).status_code==422
