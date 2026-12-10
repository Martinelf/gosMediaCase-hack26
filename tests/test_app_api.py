import asyncio

import httpx

from app.main import create_app


def test_new_app_serves_video_page_and_only_video_api(settings, provider):
    async def run():
        app = create_app(settings, provider)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                page = await client.get('/video')
                assert page.status_code == 200
                assert 'Проверка сюжетов' in page.text and 'folder.js' in page.text and 'ФотоПоиск' not in page.text
                paths = (await client.get('/openapi.json')).json()['paths']
                assert '/api/videos' in paths and '/api/folder-checks' in paths and '/api/analyze' not in paths
                assert (await client.get('/api/analyze')).status_code == 404
                assert (await client.get('/health/live')).status_code == 200
                assert (await client.get('/health/ready')).status_code == 200
                assert (await client.get('/static/folder.js')).status_code == 200
    asyncio.run(run())


def test_new_video_api_preserves_access_token_gate(settings, provider):
    settings.service_token = 'test-access-token'
    async def run():
        app = create_app(settings, provider)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                assert (await client.get('/api/config')).status_code == 401
                response = await client.get('/api/config', headers={'Authorization': 'Bearer test-access-token'})
                assert response.status_code == 200
    asyncio.run(run())
