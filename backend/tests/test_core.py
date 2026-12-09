"""In-process workflow checks, requiring no loopback sockets or HTTP listener.

Mock coroutines complete synchronously. Deliberately fail if any operation starts
real asynchronous I/O: these checks are not a replacement for ASGI/HTTP tests.
"""
import tempfile
import pytest
from fastapi import BackgroundTasks, HTTPException, UploadFile
from pydantic import ValidationError
from backend import main, ai_client, mock_service
from backend.schemas import ReportCreate, ConfirmCriteria, MaterialUpdate, Criteria, AnalyzeResponse, Segment
from backend.db import Base, engine, Session, Report, File


def complete(coroutine):
    try:
        coroutine.send(None)
    except StopIteration as result:
        return result.value
    finally:
        coroutine.close()
    raise AssertionError('Unexpected async I/O in an in-process check')


@pytest.fixture(autouse=True)
def database():
    Base.metadata.create_all(engine)


def create():
    return main.create_report(ReportCreate(organization='Редакция «Тест»', project='Развитие края', month=12, year=2026))['id']


def upload(identifier, kind, filename, content=b'demo fixture'):
    f = tempfile.SpooledTemporaryFile()
    f.write(content)
    f.seek(0)
    return complete(main.upload_file(identifier, kind, UploadFile(file=f, filename=filename)))


def ready(identifier):
    for kind in ['regulation', 'agreement', 'project', 'report']:
        upload(identifier, kind, kind + '.txt')
    tasks = BackgroundTasks()
    complete(main.start_extract(identifier, tasks))
    assert main.report_detail(identifier)['status'] == 'extracting'
    complete(tasks())
    report = main.report_detail(identifier)
    assert report['status'] == 'criteria'
    payload = ConfirmCriteria(criteria=report['criteria'])
    complete(main.confirm(identifier, payload))
    assert main.report_detail(identifier)['confirmed']


def test_full_in_process_workflow_and_pdf():
    identifier = create()
    ready(identifier)
    m = upload(identifier, 'media', '../../school.mp4')
    assert m['original_name'] == 'school.mp4'
    complete(main.update_material(identifier, m['id'], MaterialUpdate(title='Школа', declared_type='news')))
    tasks = BackgroundTasks()
    complete(main.start_analysis(identifier, tasks))
    assert main.report_detail(identifier)['status'] == 'analyzing'
    complete(tasks())
    result = main.report_detail(identifier)
    assert result['status'] == 'completed'
    assert result['stats']['processed'] == 1
    assert result['materials'][0]['title'] == 'Школа'
    assert result['materials'][0]['result']['transcript'][1]['start'] == 10
    response = main.conclusion(identifier)
    assert response.body.startswith(b'%PDF-')
    assert len(response.body) > 5000
    assert 'ДЕМОНСТРАЦИОННЫЕ ДАННЫЕ' in main.conclusion_html(identifier).body.decode()
    with pytest.raises(HTTPException) as exc:
        complete(main.delete_file(identifier, m['id']))
    assert exc.value.status_code == 409


def test_failed_analysis_and_retry(monkeypatch):
    identifier = create()
    ready(identifier)
    m = upload(identifier, 'media', 'audio.wav')
    original = ai_client.call

    async def fail(path, payload):
        raise TimeoutError('fixture')

    monkeypatch.setattr(ai_client, 'call', fail)
    tasks = BackgroundTasks()
    complete(main.start_analysis(identifier, tasks))
    complete(tasks())
    report = main.report_detail(identifier)
    assert report['stats']['error'] == 1
    assert all(c['status'] == 'review' for c in report['aggregate_checks'])
    monkeypatch.setattr(ai_client, 'call', original)
    tasks = BackgroundTasks()
    complete(main.retry(identifier, m['id'], tasks))
    complete(tasks())
    assert main.report_detail(identifier)['stats']['error'] == 0
    assert main.report_detail(identifier)['batch_result'] is not None
    assert main.report_detail(identifier)['batch_error'] is None


def test_upload_rules_and_ownership():
    identifier = create()
    with pytest.raises(HTTPException) as exc:
        upload(identifier, 'regulation', 'bad.exe')
    assert exc.value.status_code == 415
    ready(identifier)
    m = upload(identifier, 'media', 'audio.wav')
    other = create()
    with pytest.raises(HTTPException) as exc:
        main.content(other, m['id'])
    assert exc.value.status_code == 404
    complete(main.delete_file(identifier, m['id']))
    assert main.report_detail(identifier)['stats']['total'] == 0
    with pytest.raises(HTTPException):
        main.file_path('../outside.pdf')


def test_contract_rejects_bad_numbers_and_intervals():
    with pytest.raises(ValidationError):
        Criteria(min_duration_by_type={'news': -1})
    with pytest.raises(ValidationError):
        Segment(start=10, end=2, text='wrong')
    with pytest.raises(ValidationError):
        AnalyzeResponse(status='success', duration_sec=20, topic='', summary='', transcript=[], checks=[])


def test_mode_switch_never_mixes_real_and_demo(monkeypatch):
    identifier = create()
    ready(identifier)
    upload(identifier, 'media', 'audio.wav')

    async def real_health():
        from backend.schemas import HealthResponse
        return HealthResponse(mode='real')

    monkeypatch.setattr(ai_client, 'health', real_health)
    tasks = BackgroundTasks()
    complete(main.start_analysis(identifier, tasks))
    complete(tasks())
    report = main.report_detail(identifier)
    assert report['stats']['error'] == 1
    assert report['stats']['passed'] == 0


def test_restart_recovers_interrupted_work():
    identifier = create()
    ready(identifier)
    upload(identifier, 'media', 'audio.wav')
    complete(main.start_analysis(identifier, BackgroundTasks()))
    manager = main.lifespan(main.app)
    complete(manager.__aenter__())
    complete(manager.__aexit__(None, None, None))
    report = main.report_detail(identifier)
    assert report['status'] == 'completed'
    assert report['stats']['error'] == 1


def test_real_http_client_validates_transport_and_response(monkeypatch):
    import json
    import httpx
    from backend.schemas import AnalyzeRequest
    original_client = httpx.AsyncClient
    payload = AnalyzeRequest(file_path='reports/test/a.wav', declared_type='news', declared_title='Тест',
                             criteria=Criteria(region='Красноярский край'), min_duration_sec=70)
    captured = []

    def handler(request):
        captured.append(request)
        if request.url.path == '/health':
            return httpx.Response(200, json={'status': 'ok', 'mode': 'real', 'contract_version': '1.0'})
        return httpx.Response(200, json=mock_service.analyze(payload).model_dump())

    monkeypatch.setattr(ai_client, 'AI_MODE', 'http')
    monkeypatch.setattr(ai_client, 'AI_URL', 'http://ai:8001')
    monkeypatch.setattr(ai_client.httpx, 'AsyncClient', lambda **kw: original_client(transport=httpx.MockTransport(handler), **kw))
    assert complete(ai_client.health()).mode == 'real'
    result = complete(ai_client.call('/analyze-media', payload))
    assert result.duration_sec > 0
    assert str(captured[-1].url) == 'http://ai:8001/analyze-media'
    assert json.loads(captured[-1].content)['min_duration_sec'] == 70

    def invalid(request):
        return httpx.Response(200, json={'status': 'passed'})

    monkeypatch.setattr(ai_client.httpx, 'AsyncClient', lambda **kw: original_client(transport=httpx.MockTransport(invalid), **kw))
    with pytest.raises(ValidationError):
        complete(ai_client.call('/analyze-media', payload))


def test_additive_migration_keeps_legacy_annual_plan_and_is_idempotent(monkeypatch, tmp_path):
    import json
    from sqlalchemy import create_engine, text, inspect
    from backend import db as database
    legacy = create_engine('sqlite:///' + (tmp_path / 'legacy.db').as_posix())
    with legacy.begin() as connection:
        connection.execute(text('CREATE TABLE reports (id TEXT PRIMARY KEY, criteria JSON)'))
        connection.execute(text('CREATE TABLE files (id TEXT PRIMARY KEY, file_path TEXT)'))
        connection.execute(text('INSERT INTO reports VALUES (:id, :criteria)'),
                           {'id': 'old', 'criteria': json.dumps({'material_count': 145, 'total_duration_sec': 21300})})
    monkeypatch.setattr(database, 'engine', legacy)
    database.initialize_database()
    database.initialize_database()
    with legacy.connect() as connection:
        row = connection.execute(text('SELECT criteria, monthly_plan, batch_result FROM reports')).one()
        assert json.loads(row.criteria)['material_count'] == 145
        assert row.monthly_plan is None
        assert row.batch_result is None
        assert 'sha256' in {c['name'] for c in inspect(connection).get_columns('files')}
    legacy.dispose()
