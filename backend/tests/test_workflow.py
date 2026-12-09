import io
import os
import tempfile
from pathlib import Path
import pytest

_temporary = tempfile.TemporaryDirectory(prefix='mediacontrol-tests-')
os.environ['STORAGE_DIR'] = _temporary.name
os.environ['AI_MODE'] = 'mock'
os.environ.pop('DATABASE_URL', None)

from fastapi.testclient import TestClient
from backend.main import app
from backend import ai_client
from backend.schemas import AnalyzeResponse


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def create(client):
    res = client.post('/api/reports', json={'organization': 'Тестовое СМИ', 'project': 'Новости края', 'month': 12, 'year': 2026})
    assert res.status_code == 201
    return res.json()['id']


def documents(client, report_id):
    for kind in ['regulation', 'agreement', 'project', 'report']:
        res = client.post(f'/api/reports/{report_id}/files', data={'kind': kind}, files={'file': (kind + '.txt', 'Тестовый документ'.encode(), 'text/plain')})
        assert res.status_code == 201
    res = client.post(f'/api/reports/{report_id}/extract')
    assert res.status_code == 202
    report = client.get(f'/api/reports/{report_id}').json()
    assert report['status'] == 'criteria'
    return report


def ready(client, report_id):
    report = documents(client, report_id)
    report['criteria']['material_count'] = 1
    res = client.post(f'/api/reports/{report_id}/confirm', json={'criteria': report['criteria']})
    assert res.status_code == 200
    assert res.json()['status'] == 'ready'


def media(client, report_id, filename='video.mp4'):
    res = client.post(f'/api/reports/{report_id}/files', data={'kind': 'media'}, files={'file': (filename, b'0123456789' * 100, 'video/mp4')})
    assert res.status_code == 201
    return res.json()


def test_full_browser_workflow_api(client):
    identifier = create(client)
    assert client.post(f'/api/reports/{identifier}/analyze').status_code == 409
    assert client.post(f'/api/reports/{identifier}/extract').status_code == 422
    ready(client, identifier)
    m = media(client, identifier, '../../video.mp4')
    assert m['original_name'] == 'video.mp4'
    res = client.patch(f'/api/reports/{identifier}/materials/{m["id"]}', json={'title': 'Строительство школы', 'declared_type': 'news'})
    assert res.status_code == 200
    assert client.post(f'/api/reports/{identifier}/analyze').status_code == 202
    report = client.get(f'/api/reports/{identifier}').json()
    assert report['status'] == 'completed'
    assert report['stats']['processed'] == 1
    assert report['mode'] == 'mock'
    assert report['materials'][0]['result']['transcript'][1]['start'] == 10
    assert report['aggregate_checks'][0]['actual'] == 1
    assert client.post(f'/api/reports/{identifier}/analyze').status_code == 409
    assert client.delete(f'/api/reports/{identifier}/files/{m["id"]}').status_code == 409
    content = client.get(m['url'], headers={'Range': 'bytes=10-19'})
    assert content.status_code == 206
    assert content.content == b'0123456789'
    pdf = client.get(f'/api/reports/{identifier}/conclusion.pdf')
    assert pdf.status_code == 200
    assert pdf.content.startswith(b'%PDF-')
    assert len(pdf.content) > 5000
    html = client.get(f'/api/reports/{identifier}/conclusion.html')
    assert 'ДЕМОНСТРАЦИОННЫЕ ДАННЫЕ' in html.text
    assert any(r['id'] == identifier for r in client.get('/api/reports').json())


def test_failure_retry_and_no_false_totals(client, monkeypatch):
    identifier = create(client)
    ready(client, identifier)
    m = media(client, identifier)
    original = ai_client.call

    async def fail(path, payload):
        if path == '/analyze-media':
            raise TimeoutError('fixture')
        return await original(path, payload)

    monkeypatch.setattr(ai_client, 'call', fail)
    client.post(f'/api/reports/{identifier}/analyze')
    report = client.get(f'/api/reports/{identifier}').json()
    assert report['stats']['error'] == 1
    assert report['stats']['passed'] == 0
    assert all(c['status'] == 'review' for c in report['aggregate_checks'])
    monkeypatch.setattr(ai_client, 'call', original)
    assert client.post(f'/api/reports/{identifier}/materials/{m["id"]}/retry').status_code == 202
    report = client.get(f'/api/reports/{identifier}').json()
    assert report['stats']['error'] == 0
    assert report['stats']['processed'] == 1


def test_validation_and_file_ownership(client):
    identifier = create(client)
    other = create(client)
    res = client.post(f'/api/reports/{identifier}/files', data={'kind': 'regulation'}, files={'file': ('bad.exe', b'x')})
    assert res.status_code == 415
    assert client.post(f'/api/reports/{identifier}/files', data={'kind': 'media'}, files={'file': ('a.mp4', b'x')}).status_code == 409
    ready(client, identifier)
    m = media(client, identifier)
    assert client.get(f'/api/reports/{other}/files/{m["id"]}/content').status_code == 404
    assert client.get(f'/api/reports/{identifier}/conclusion.pdf').status_code == 409
    assert client.delete(f'/api/reports/{identifier}/files/{m["id"]}').status_code == 204
    assert client.get(m['url']).status_code == 404


def test_document_service_failure_recovery(client, monkeypatch):
    identifier = create(client)
    original = ai_client.call

    async def fail(path, payload):
        raise ValueError('invalid contract')

    monkeypatch.setattr(ai_client, 'call', fail)
    for kind in ['regulation', 'agreement', 'project', 'report']:
        client.post(f'/api/reports/{identifier}/files', data={'kind': kind}, files={'file': (kind + '.txt', b'test')})
    client.post(f'/api/reports/{identifier}/extract')
    report = client.get(f'/api/reports/{identifier}').json()
    assert report['status'] == 'documents_error'
    assert report['error']
    monkeypatch.setattr(ai_client, 'call', original)
    client.post(f'/api/reports/{identifier}/extract')
    assert client.get(f'/api/reports/{identifier}').json()['status'] == 'criteria'
