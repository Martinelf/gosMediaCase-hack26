"""Backend <-> unchanged real AI app over HTTPX ASGI transport, without TCP.

Only thread scheduling is replaced with inline execution for synchronous AI
handlers: Windows sandbox cannot create asyncio's loopback socketpair. Requests
still pass through the real FastAPI routes, validation and response serialization.
No credentials, LLM requests or model downloads are used in these regressions.
"""
import hashlib
import io
import os
from pathlib import Path
import sys
import wave
import httpx
import pytest
from fastapi import BackgroundTasks
from backend import main, ai_client
from backend.db import Base, engine, Session, Report, File
from backend.schemas import Criteria, MonthlyPlan, ReportCreate, ConfirmCriteria
from backend.tests.test_core import complete, upload


@pytest.fixture
def real_ai(monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[2]
    options = [Path(os.environ['AI_SERVICE_SOURCE'])] if os.getenv('AI_SERVICE_SOURCE') else [
        root / 'ai_service', root.parent / 'ai-service' / 'ai_service']
    source = next((p for p in options if (p / 'app' / 'main.py').is_file()), None)
    if source is None:
        pytest.skip('Real AI source required: set AI_SERVICE_SOURCE to ai_service directory')
    monkeypatch.syspath_prepend(str(source.parent))
    # Do not let the service's local dotenv opt tests into cloud use or secrets.
    for key, value in {'AI_ALLOW_CLOUD': 'false', 'AI_ASR_ENABLED': 'false',
                       'GIGACHAT_CREDENTIALS': '', 'GIGACHAT_ACCESS_TOKEN': '',
                       'AI_CACHE_ROOT': str(tmp_path / 'cache')}.items():
        monkeypatch.setenv(key, value)
    from ai_service.app.main import create_app
    from ai_service.app.config import Settings
    from backend.db import STORAGE
    ai_app = create_app(Settings(storage_root=STORAGE, cache_root=tmp_path / 'cache',
        asr_enabled=False, allow_cloud=False, gigachat_credentials='', gigachat_token=''))
    import fastapi.routing
    import fastapi.dependencies.utils
    import httpx._transports.asgi

    async def inline(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(fastapi.routing, 'run_in_threadpool', inline)
    monkeypatch.setattr(fastapi.dependencies.utils, 'run_in_threadpool', inline)
    monkeypatch.setattr(httpx._transports.asgi, 'is_running_trio', lambda: False)
    original_client = httpx.AsyncClient
    requests = []

    class RecordingTransport(httpx.ASGITransport):
        async def handle_async_request(self, request):
            requests.append((request.url.path, request.content))
            return await super().handle_async_request(request)

    monkeypatch.setattr(ai_client, 'AI_MODE', 'http')
    monkeypatch.setattr(ai_client, 'AI_URL', 'http://real-ai:8001')
    monkeypatch.setattr(ai_client.httpx, 'AsyncClient', lambda **kw: original_client(transport=RecordingTransport(ai_app), **kw))
    Base.metadata.create_all(engine)
    assert complete(ai_client.health()).mode == 'real'
    return ai_app, requests


def monthly_report(count=10, duration=None, confirmed=True):
    identifier = main.create_report(ReportCreate(organization='Регрессия', project='Годовой проект', month=1, year=2026))['id']
    with Session.begin() as db:
        r = db.get(Report, identifier)
        r.criteria = Criteria(material_count=145, total_duration_sec=21300).model_dump()
        r.monthly_plan = MonthlyPlan(material_count=count, total_duration_sec=duration, confirmed=confirmed).model_dump()
        r.status = 'ready'
        r.confirmed = True
        r.mode = 'real'
    return identifier


def analyzed_files(identifier, count, duplicate=False):
    for i in range(count):
        content = b'the same original' if duplicate else f'original-{i}'.encode()
        f = upload(identifier, 'media', f'video-{i}.mp4', content)
        assert f['sha256'] == hashlib.sha256(content).hexdigest()
        with Session.begin() as db:
            row = db.get(File, f['id'])
            row.status = 'passed'
            row.result = {'status': 'passed', 'duration_sec': 100, 'topic': 'Образование',
                          'summary': 'Тест числовых правил', 'transcript': [], 'checks': []}


def check_batch(identifier):
    with Session.begin() as db:
        db.get(Report, identifier).status = 'completed'
    tasks = BackgroundTasks()
    complete(main.retry_batch(identifier, tasks))
    complete(tasks())
    report = main.report_detail(identifier)
    assert report['batch_error'] is None, report['batch_error']
    return report, {c['name']: c for c in report['aggregate_checks']}


def test_january_ten_unique_meets_ten_and_not_annual_145(real_ai):
    identifier = monthly_report()
    analyzed_files(identifier, 10)
    report, checks = check_batch(identifier)
    assert checks['material_count']['status'] == 'passed'
    assert checks['material_count']['expected'] == 10
    assert checks['material_count']['actual'] == 10
    assert checks['total_duration']['status'] == 'review'
    assert report['annual_plan']['material_count'] == 145
    assert report['annual_plan']['total_duration_sec'] == 21300
    assert report['aggregate_checks'] == [c for c in report['batch_result']['checks'] if c['name'] in ('material_count', 'total_duration')]
    import json
    request = json.loads([body for path, body in real_ai[1] if path == '/check-batch'][-1])
    assert request['planned_count'] == 10
    assert request['planned_duration_sec'] is None
    assert request['period_start'] == '2026-01-01'
    assert request['period_end'] == '2026-01-31'


def test_january_nine_unique_violates_ten(real_ai):
    identifier = monthly_report()
    analyzed_files(identifier, 9)
    _, checks = check_batch(identifier)
    assert checks['material_count']['status'] == 'violation'
    assert checks['material_count']['actual'] == 9
    assert checks['material_count']['expected'] == 10


def test_duplicate_is_detected_and_duration_is_not_doubled(real_ai, monkeypatch):
    identifier = monthly_report(count=1, duration=100)
    analyzed_files(identifier, 2, duplicate=True)
    report, checks = check_batch(identifier)
    assert checks['material_count']['actual'] == 1
    assert checks['total_duration']['actual'] == 100
    assert checks['total_duration']['status'] == 'passed'
    assert report['stats']['total'] == 2
    assert report['stats']['unique_total'] == 1
    assert report['stats']['duplicates'] == 1
    assert report['stats']['duration_sec'] == 100
    assert len(report['duplicate_groups'][0]) == 2
    assert any(c['name'] == 'duplicates' and c['status'] == 'violation' for c in report['batch_checks'])
    with Session() as db:
        assert db.get(Report, identifier).batch_result['checks'] == report['batch_result']['checks']
    from backend import pdf
    original_paragraph = pdf.Paragraph
    paragraphs = []

    def record(text, style):
        paragraphs.append(text)
        return original_paragraph(text, style)

    monkeypatch.setattr(pdf, 'Paragraph', record)
    assert main.conclusion(identifier).body.startswith(b'%PDF-')
    assert any('Годовые показатели' in p for p in paragraphs)
    assert any('Норматив отчётного месяца 01.2026' in p for p in paragraphs)
    assert any('Дубликаты SHA-256' in p for p in paragraphs)
    html = main.conclusion_html(identifier).body.decode()
    assert 'Дубликаты' in html and 'Годовой план не применяется' in html
    from backend.pdf import recommendation
    assert 'несоответствия' in recommendation(report)


@pytest.mark.parametrize('count,confirmed', [(None, True), (10, False)])
def test_missing_or_unconfirmed_monthly_norm_requires_review(real_ai, count, confirmed):
    identifier = monthly_report(count=count, confirmed=confirmed)
    analyzed_files(identifier, 10)
    _, checks = check_batch(identifier)
    assert checks['material_count']['status'] == 'review'
    assert checks['material_count']['expected'] is None
    assert checks['total_duration']['status'] == 'review'


def test_annual_duration_never_becomes_monthly_requirement(real_ai):
    identifier = monthly_report(count=None, duration=None)
    analyzed_files(identifier, 1)
    report, checks = check_batch(identifier)
    assert all(c['status'] == 'review' and c['expected'] is None for c in checks.values())
    assert report['annual_plan']['total_duration_sec'] == 21300


def test_failed_batch_requires_review_and_retry_replaces_all_checks(real_ai, monkeypatch):
    identifier = monthly_report(count=1)
    analyzed_files(identifier, 1)
    original = ai_client.call

    async def fail(path, payload):
        if path == '/check-batch':
            raise TimeoutError('batch unavailable')
        return await original(path, payload)

    monkeypatch.setattr(ai_client, 'call', fail)
    complete(main.run_batch(identifier))
    with Session.begin() as db:
        db.get(Report, identifier).status = 'completed'
    report = main.report_detail(identifier)
    assert report['batch_error']
    assert report['batch_result'] is None
    assert all(c['status'] == 'review' for c in report['aggregate_checks'])
    monkeypatch.setattr(ai_client, 'call', original)
    report, checks = check_batch(identifier)
    assert checks['material_count']['status'] == 'passed'
    assert report['batch_error'] is None


def test_contradictory_batch_totals_are_rejected_instead_of_local_verdicts(real_ai, monkeypatch):
    identifier = monthly_report(count=1, duration=100)
    analyzed_files(identifier, 2, duplicate=True)
    original = ai_client.call

    async def wrong_total(path, payload):
        response = await original(path, payload)
        if path == '/check-batch':
            next(c for c in response.checks if c.name == 'total_duration').actual = 200
        return response

    monkeypatch.setattr(ai_client, 'call', wrong_total)
    complete(main.run_batch(identifier))
    with Session.begin() as db:
        db.get(Report, identifier).status = 'completed'
    report = main.report_detail(identifier)
    assert report['batch_result'] is None
    assert report['batch_error']
    assert report['stats']['duration_sec'] == 100
    assert all(c['status'] == 'review' for c in report['aggregate_checks'])


def test_real_project_document_extracts_annual_and_january_separately(real_ai):
    root = Path(__file__).resolve().parents[2]
    example = Path(os.environ.get('AI_PROJECT_EXAMPLE', str(root.parent / 'Конкурс' / 'Пример.docx')))
    if not example.is_file():
        pytest.skip('Attach project example or set AI_PROJECT_EXAMPLE')
    identifier = main.create_report(ReportCreate(organization='Тест Пример.docx', project='Телепроект', month=1, year=2026))['id']
    for kind in ['regulation', 'agreement', 'report']:
        upload(identifier, kind, kind + '.txt', 'Тестовый документ без требований'.encode())
    upload(identifier, 'project', 'Пример.docx', example.read_bytes())
    tasks = BackgroundTasks()
    complete(main.start_extract(identifier, tasks))
    complete(tasks())
    report = main.report_detail(identifier)
    assert report['status'] == 'criteria', report['error']
    assert report['annual_plan']['material_count'] == 145
    assert report['annual_plan']['total_duration_sec'] == 21300
    assert report['extraction_details']['criteria']['monthly_schedule']['1']['total'] == 10
    assert report['monthly_plan']['material_count'] == 10
    assert report['monthly_plan']['total_duration_sec'] is None
    assert not report['monthly_plan']['confirmed']
    complete(main.confirm(identifier, ConfirmCriteria(criteria=report['criteria'],
        monthly_plan=MonthlyPlan(**(report['monthly_plan'] | {'confirmed': True})))))
    analyzed_files(identifier, 10)
    report, checks = check_batch(identifier)
    assert checks['material_count']['status'] == 'passed'
    assert checks['total_duration']['status'] == 'review'


def test_real_media_endpoint_without_asr_never_claims_success(real_ai):
    from backend.schemas import AnalyzeRequest
    identifier = monthly_report()
    audio = io.BytesIO()
    with wave.open(audio, 'wb') as sound:
        sound.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        sound.writeframes(b'\0\0' * 8000)
    stored = upload(identifier, 'media', 'probe.wav', audio.getvalue())
    result = complete(ai_client.call('/analyze-media', AnalyzeRequest(file_path=stored['file_path'],
        declared_type='news', declared_title='Проверка FFprobe', criteria=Criteria(), min_duration_sec=70)))
    assert result.duration_sec == 1
    assert result.status == 'error'
    assert any(c.name == 'sha256' and c.actual == stored['sha256'] for c in result.checks)
    assert any(c.name == 'transcription' and c.status == 'error' for c in result.checks)
