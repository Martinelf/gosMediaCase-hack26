import asyncio
import json

import httpx
from fastapi.testclient import TestClient

from app.logging_config import configure_logging, logger, protect_text, request_id_context, sensitive_text_context
from app.main import create_app
from app.providers import CallBudget, ProviderError, YandexProvider


def records(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


def test_detailed_failed_generation_is_logged_with_request_id(settings, image_bytes):
    def handler(request):
        return httpx.Response(200, json={'status': 'failed', 'error': {
            'code': 'model_call_error',
            'message': "Input should be 'low', 'medium' or 'high'; input_value=PRIVATE_INPUT_TEXT",
            'details': {'parameter': 'reasoning.effort', 'input': 'PRIVATE_INPUT_TEXT'},
        }})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            app = create_app(settings, YandexProvider(settings, upstream))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                    return await client.post('/api/analyze',files={
                        'image': ('sample.png',image_bytes,'image/png')})

    response = asyncio.run(run())
    assert response.status_code == 503
    rows = records(settings.log_file)
    error = next(r for r in rows if r['event']=='provider.generation_error')
    assert error['request_id'] == response.json()['request_id']
    assert error['stage']=='vision'
    assert error['provider_error']['code']=='model_call_error'
    assert "Input should be 'low', 'medium' or 'high'" in error['provider_error']['message']
    assert any('traceback' in r and 'ProviderError' in r['traceback'] for r in rows)
    assert any(r['event']=='request.completed' and r['http_status']==503 for r in rows)
    text=settings.log_file.read_text(encoding='utf-8')
    assert 'PRIVATE_INPUT_TEXT' not in text
    assert 'test-only-key' not in text
    assert 'data:image' not in text


def test_http_error_message_and_status_are_in_log(settings):
    configure_logging(settings)
    def handler(request):
        return httpx.Response(403,json={'code':7,'message':'Permission denied for model',
            'details':{'authorization':'Bearer PRIVATE_TOKEN','api_key':'test-only-key'}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            try:
                await YandexProvider(settings,client).web_search('PRIVATE_QUERY',CallBudget(1))
            except ProviderError:
                pass

    asyncio.run(run())
    error=next(r for r in records(settings.log_file) if r['event']=='provider.http_error')
    assert error['http_status']==403
    assert error['provider_error']['message']=='Permission denied for model'
    text=settings.log_file.read_text(encoding='utf-8')
    assert 'PRIVATE_TOKEN' not in text and 'PRIVATE_QUERY' not in text and 'test-only-key' not in text


def test_log_redacts_context_secrets_images_and_exception_input(settings):
    configure_logging(settings)
    token=sensitive_text_context.set(())
    request_token=request_id_context.set('test-request-id')
    try:
        protect_text('PRIVATE_RECOGNIZED_TEXT')
        logger.error('test.redaction',extra={'fields':{
            'provider_error':{'message':'test-only-key PRIVATE_RECOGNIZED_TEXT data:image/png;base64,QUJDRA==',
                              'details':{'input_value':'PRIVATE_INPUT','headers':{'Authorization':'SECRET'}}}}})
        try:
            raise RuntimeError('validation failure; input_value=PRIVATE_TRACEBACK_INPUT')
        except RuntimeError:
            logger.exception('test.traceback')
    finally:
        sensitive_text_context.reset(token)
        request_id_context.reset(request_token)
    text=settings.log_file.read_text(encoding='utf-8')
    assert all(value not in text for value in (
        'test-only-key','PRIVATE_RECOGNIZED_TEXT','QUJDRA==','PRIVATE_INPUT','PRIVATE_TRACEBACK_INPUT','SECRET'))
    assert records(settings.log_file)[0]['request_id']=='test-request-id'
    assert 'traceback' in records(settings.log_file)[1]


def test_logs_rotate_and_configuration_does_not_duplicate_handlers(settings):
    settings.log_max_bytes=1024
    settings.log_backup_count=2
    configure_logging(settings)
    configure_logging(settings)
    logger.info('single.record')
    assert sum(r['event']=='single.record' for r in records(settings.log_file))==1
    for i in range(25):
        logger.info('rotation.test',extra={'fields':{'index':i,'description':'x'*200}})
    assert settings.log_file.exists()
    assert settings.log_file.with_name('service.log.1').exists()
    assert settings.log_file.with_name('service.log.2').exists()
    assert not settings.log_file.with_name('service.log.3').exists()


def test_success_does_not_log_question_history_or_ocr(settings, provider, image_bytes):
    with TestClient(create_app(settings,provider)) as client:
        response=client.post('/api/analyze',files={'image':('private-name.png',image_bytes,'image/png')},data={
            'question':'PRIVATE_QUESTION','history':'[{"role":"user","content":"PRIVATE_HISTORY"}]','ocr':'on'})
    assert response.status_code==200
    text=settings.log_file.read_text(encoding='utf-8')
    assert all(x not in text for x in ('PRIVATE_QUESTION','PRIVATE_HISTORY','private-name.png','Тестовый текст 123'))
    rows=records(settings.log_file)
    assert any(r['event']=='analysis.stage_started' for r in rows)
    assert any(r['event']=='analysis.completed' for r in rows)
    assert any(r['event']=='request.completed' and r['request_id']==response.json()['request_id'] for r in rows)
