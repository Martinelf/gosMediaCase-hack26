from fastapi.testclient import TestClient

from app.main import create_app


def test_only_video_page(settings):
    with TestClient(create_app(settings)) as client:
        home = client.get('/')
        assert home.url.path == '/video'
        assert 'Проверка сюжетов' in home.text
        for asset in ('folder.css', 'folder.js'):
            assert client.get('/static/' + asset).status_code == 200
        for path in ('/static/batch.html', '/docs', '/redoc', '/api/batches', '/api/videos'):
            assert client.get(path).status_code == 404


def test_gate(settings):
    settings.service_token = 'test-secret'
    with TestClient(create_app(settings)) as client:
        assert client.post('/api/folder-checks', json={}).status_code == 401
        auth = {'Authorization': 'Bearer test-secret'}
        assert client.post('/api/folder-checks', json={}, headers=auth).status_code == 201
