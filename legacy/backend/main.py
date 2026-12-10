import asyncio
import hashlib
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4
from fastapi import FastAPI, UploadFile, File as Upload, Form, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from sqlalchemy import select
from backend.db import Session, STORAGE, Report, File, initialize_database
from backend.schemas import (ReportCreate, Criteria, ConfirmCriteria, MaterialUpdate, Document,
    DocumentRequest, CheckDocumentsRequest, AnalyzeRequest)
from backend import ai_client
from backend.batch import aggregate, extracted_plans, batch_request, unique_media, unique_duration, NUMERIC_CHECKS

logger = logging.getLogger(__name__)
locks: dict[str, asyncio.Lock] = {}
BUSY = {'extracting', 'analyzing'}
DOC_EXT = {'.pdf', '.docx', '.xlsx', '.xls', '.doc', '.txt', '.csv', '.png', '.jpg', '.jpeg'}
MEDIA_EXT = {'.mp4', '.mp3', '.wav'}
KINDS = {'regulation', 'agreement', 'project', 'report', 'financial', 'media'}
MAX_BYTES = int(os.getenv('MAX_UPLOAD_MB', '2048')) * 1024 * 1024


@asynccontextmanager
async def lifespan(app):
    initialize_database()
    # A process restart must never leave jobs silently stuck forever.
    with Session.begin() as db:
        for r in db.scalars(select(Report).where(Report.status.in_(BUSY))):
            was_extracting = r.status == 'extracting'
            r.status = 'documents_error' if was_extracting else 'completed'
            r.error = 'Обработка прервана перезапуском сервера. Повторите операцию.'
            r.batch_result = None
            r.batch_error = r.error if not was_extracting else None
            for f in db.scalars(select(File).where(File.report_id == r.id, File.kind == 'media', File.status.in_(['processing', 'pending']))):
                f.status = 'error'
                f.error = r.error
    yield


app = FastAPI(title='МедиаКонтроль', version='1.0.0', lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=os.getenv('CORS_ORIGINS', 'http://localhost:5173,http://localhost:8080').split(','),
                   allow_methods=['GET', 'POST', 'PATCH', 'DELETE'], allow_headers=['Content-Type'])


def lock(report_id):
    return locks.setdefault(report_id, asyncio.Lock())


def get_report(db, report_id):
    r = db.get(Report, report_id)
    if r is None:
        raise HTTPException(404, 'Проверка не найдена')
    return r


def file_path(relative):
    path = (STORAGE / relative).resolve()
    if not path.is_relative_to(STORAGE):
        raise HTTPException(400, 'Недопустимый путь')
    return path


def encode_file(f):
    return {key: getattr(f, key) for key in ('id', 'kind', 'original_name', 'size', 'sha256', 'file_path', 'title', 'declared_type', 'status', 'error', 'result')} | {
        'url': f'/api/reports/{f.report_id}/files/{f.id}/content'}


def encode_report(db, r, detail=True):
    files = list(db.scalars(select(File).where(File.report_id == r.id).order_by(File.id)))
    media = [f for f in files if f.kind == 'media']
    unique, duplicates = unique_media(media)
    totals = aggregate(r, media)
    batch_checks = (r.batch_result or {}).get('checks', [])
    extra_batch = [c for c in batch_checks if c['name'] not in NUMERIC_CHECKS]
    stats = {'total': len(media), 'processed': sum(f.status in ('passed', 'violation', 'review', 'error') for f in media),
             'passed': sum(f.status == 'passed' for f in media), 'violation': sum(f.status == 'violation' for f in media),
             'review': sum(f.status == 'review' for f in media), 'error': sum(f.status == 'error' for f in media),
             'unique_total': len(unique), 'duplicates': len(media) - len(unique),
             'duration_sec': unique_duration(unique)}
    stats['violations_total'] = (sum(c['status'] == 'violation' for c in r.document_checks + totals + extra_batch) +
                                 sum(sum(c['status'] == 'violation' for c in (f.result or {}).get('checks', [])) or int(f.status == 'violation') for f in media))
    value = {key: getattr(r, key) for key in ('id', 'organization', 'project', 'month', 'year', 'created_at', 'status', 'mode', 'confirmed', 'error')}
    value['stats'] = stats
    if detail:
        value.update(criteria=r.criteria, warnings=r.warnings, document_checks=r.document_checks,
                     annual_plan={key: (r.criteria or {}).get(key) for key in ('year', 'material_count', 'total_duration_sec')},
                     monthly_plan=r.monthly_plan or {'material_count': None, 'total_duration_sec': None, 'confirmed': False},
                     extraction_details=r.extraction_details, batch_checks=extra_batch, batch_error=r.batch_error,
                     batch_result=r.batch_result,
                     duplicate_groups=[[{'id': f.id, 'title': f.title, 'original_name': f.original_name} for f in group] for group in duplicates],
                     aggregate_checks=totals, documents=[encode_file(f) for f in files if f.kind != 'media'],
                     materials=[encode_file(f) for f in media])
    return value


@app.get('/api/health')
async def health():
    try:
        ai = await ai_client.health()
        return {'status': 'ok', 'ai_status': 'ok', 'ai_mode': ai.mode}
    except Exception:
        return {'status': 'ok', 'ai_status': 'unavailable', 'ai_mode': 'unknown'}


@app.get('/api/reports')
def list_reports():
    with Session() as db:
        return [encode_report(db, r, False) for r in db.scalars(select(Report).order_by(Report.created_at.desc()))]


@app.post('/api/reports', status_code=201)
def create_report(payload: ReportCreate):
    if not payload.organization.strip() or not payload.project.strip():
        raise HTTPException(422, 'Название организации и проекта не может быть пустым')
    with Session.begin() as db:
        r = Report(id=str(uuid4()), **payload.model_dump(), mode='mock' if ai_client.AI_MODE == 'mock' else 'unknown')
        db.add(r)
        db.flush()
        return encode_report(db, r)


@app.get('/api/reports/{report_id}')
def report_detail(report_id: str):
    with Session() as db:
        return encode_report(db, get_report(db, report_id))


@app.post('/api/reports/{report_id}/files', status_code=201)
async def upload_file(report_id: str, kind: str = Form(...), file: UploadFile = Upload(...)):
    if kind not in KINDS:
        raise HTTPException(422, 'Неизвестный тип документа')
    original = (file.filename or 'file').replace('\\', '/').rsplit('/', 1)[-1][:255]
    ext = Path(original).suffix.lower()
    if ext not in (MEDIA_EXT if kind == 'media' else DOC_EXT):
        raise HTTPException(415, 'Неподдерживаемый формат файла')
    async with lock(report_id):
        with Session() as db:
            r = get_report(db, report_id)
            if (kind == 'media' and r.status != 'ready') or (kind != 'media' and r.status not in ('draft', 'documents_error')):
                raise HTTPException(409, 'Загрузка недоступна на текущем этапе')
        identifier = str(uuid4())
        relative = f'reports/{report_id}/{identifier}{ext}'
        target = file_path(relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        size = 0
        digest = hashlib.sha256()
        try:
            with target.open('xb') as stream:
                while chunk := await file.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise HTTPException(413, f'Файл превышает лимит {MAX_BYTES // 1024 // 1024} МБ')
                    stream.write(chunk)
                    digest.update(chunk)
            if size == 0:
                raise HTTPException(422, 'Файл пуст')
            with Session.begin() as db:
                f = File(id=identifier, report_id=report_id, kind=kind, original_name=original,
                         file_path=relative, size=size, sha256=digest.hexdigest() if kind == 'media' else None,
                         title=Path(original).stem)
                db.add(f)
                db.flush()
                return encode_file(f)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        finally:
            await file.close()


@app.delete('/api/reports/{report_id}/files/{file_id}', status_code=204)
async def delete_file(report_id: str, file_id: str):
    async with lock(report_id):
        with Session.begin() as db:
            r = get_report(db, report_id)
            f = db.get(File, file_id)
            if not f or f.report_id != report_id:
                raise HTTPException(404, 'Файл не найден')
            if (f.kind == 'media' and r.status != 'ready') or (f.kind != 'media' and r.status not in ('draft', 'documents_error')):
                raise HTTPException(409, 'Удаление недоступно на текущем этапе')
            path = file_path(f.file_path)
            db.delete(f)
        path.unlink(missing_ok=True)


@app.patch('/api/reports/{report_id}/materials/{file_id}')
async def update_material(report_id: str, file_id: str, payload: MaterialUpdate):
    async with lock(report_id):
        with Session.begin() as db:
            r = get_report(db, report_id)
            f = db.get(File, file_id)
            if not f or f.report_id != report_id or f.kind != 'media':
                raise HTTPException(404, 'Материал не найден')
            if r.status != 'ready':
                raise HTTPException(409, 'Редактирование недоступно после запуска')
            if not payload.title.strip():
                raise HTTPException(422, 'Укажите название материала')
            f.title = payload.title.strip()
            f.declared_type = payload.declared_type
            db.flush()
            return encode_file(f)


@app.get('/api/reports/{report_id}/files/{file_id}/content')
def content(report_id: str, file_id: str):
    with Session() as db:
        get_report(db, report_id)
        f = db.get(File, file_id)
        if not f or f.report_id != report_id:
            raise HTTPException(404, 'Файл не найден')
        path = file_path(f.file_path)
        if not path.is_file():
            raise HTTPException(404, 'Файл отсутствует в хранилище')
        return FileResponse(path, filename=f.original_name, content_disposition_type='inline')


def failure_message(exc):
    logger.exception('AI processing failed')
    # Do not expose server paths or remote response contents to clients.
    return f'ИИ-сервис не завершил обработку ({type(exc).__name__}). Проверьте доступность и контракт, затем повторите.'


async def extract_job(report_id):
    try:
        service = await ai_client.health()
        with Session() as db:
            r = get_report(db, report_id)
            docs = [Document(kind=f.kind, original_name=f.original_name, file_path=f.file_path)
                    for f in db.scalars(select(File).where(File.report_id == report_id, File.kind != 'media'))]
            payload = DocumentRequest(report_id=r.id, organization=r.organization, project=r.project,
                                      month=r.month, year=r.year, documents=docs)
        extracted = await ai_client.call('/extract-criteria-details', payload)
        annual, monthly = extracted_plans(extracted, payload.month, payload.year)
        checked = await ai_client.call('/check-documents', CheckDocumentsRequest(**payload.model_dump(), criteria=annual))
        with Session.begin() as db:
            r = get_report(db, report_id)
            r.mode = service.mode
            r.criteria = annual.model_dump()
            r.extraction_details = extracted.model_dump()
            r.monthly_plan = monthly.model_dump()
            r.batch_result = None
            r.batch_error = None
            r.warnings = extracted.warnings
            r.document_checks = [c.model_dump() for c in checked.checks] or [{
                'name': 'Проверка документов', 'status': 'review',
                'reason': 'ИИ-сервис не предоставил отдельных проверок документов. Требуется ручная сверка.'}]
            r.status = 'criteria'
            r.error = None
    except Exception as exc:
        error = failure_message(exc)
        with Session.begin() as db:
            r = get_report(db, report_id)
            r.status = 'documents_error'
            r.error = error


@app.post('/api/reports/{report_id}/extract', status_code=202)
async def start_extract(report_id: str, tasks: BackgroundTasks):
    async with lock(report_id):
        with Session.begin() as db:
            r = get_report(db, report_id)
            if r.status not in ('draft', 'documents_error'):
                raise HTTPException(409, 'Извлечение уже выполнено или запущено')
            kinds = set(db.scalars(select(File.kind).where(File.report_id == report_id)))
            if not {'regulation', 'agreement', 'project', 'report'}.issubset(kinds):
                raise HTTPException(422, 'Загрузите постановление, соглашение, описание проекта и письменный отчёт')
            r.status = 'extracting'
            r.error = None
        tasks.add_task(extract_job, report_id)
    return {'status': 'extracting'}


@app.post('/api/reports/{report_id}/confirm')
async def confirm(report_id: str, payload: ConfirmCriteria):
    async with lock(report_id):
        with Session.begin() as db:
            r = get_report(db, report_id)
            if r.status not in ('criteria', 'ready'):
                raise HTTPException(409, 'Критерии нельзя изменить на текущем этапе')
            r.criteria = payload.criteria.model_dump()
            r.monthly_plan = payload.monthly_plan.model_dump()
            r.batch_result = None
            r.batch_error = None
            r.confirmed = True
            r.status = 'ready'
            db.flush()
            return encode_report(db, r)


async def analyze_job(report_id, ids):
    allow_batch = False
    try:
        service = await ai_client.health()
        with Session.begin() as db:
            r = get_report(db, report_id)
            # Never mix demo extraction with real analysis, or vice versa.
            if service.mode != r.mode:
                raise RuntimeError('AI mode changed; create a new report')
        allow_batch = True
        for identifier in ids:
            try:
                with Session.begin() as db:
                    r = get_report(db, report_id)
                    f = db.get(File, identifier)
                    f.status = 'processing'
                    f.error = None
                    c = Criteria.model_validate(r.criteria)
                    payload = AnalyzeRequest(file_path=f.file_path, declared_type=f.declared_type,
                        declared_title=f.title, criteria=c, min_duration_sec=c.min_duration_by_type.get(f.declared_type))
                result = await ai_client.call('/analyze-media', payload)
                # Contradictory overall status cannot hide individual failed checks.
                statuses = {c.status for c in result.checks} | {result.status}
                final = next((s for s in ('error', 'violation', 'review', 'passed') if s in statuses), 'review')
                if not result.checks and final == 'passed':
                    final = 'review'
                with Session.begin() as db:
                    f = db.get(File, identifier)
                    f.status = final
                    f.result = result.model_dump() | {'status': final}
                    f.error = 'ИИ-сервис вернул ошибку анализа. Повторите обработку.' if final == 'error' else None
            except Exception as exc:
                error = failure_message(exc)
                with Session.begin() as db:
                    f = db.get(File, identifier)
                    f.status = 'error'
                    f.error = error
                    f.result = None
    except Exception as exc:
        error = failure_message(exc)
        with Session.begin() as db:
            r = get_report(db, report_id)
            r.error = error
            for identifier in ids:
                f = db.get(File, identifier)
                f.status = 'error'
                f.error = error
    finally:
        if allow_batch:
            await run_batch(report_id)
        with Session.begin() as db:
            r = get_report(db, report_id)
            r.status = 'completed'


async def run_batch(report_id):
    """Persist one canonical group verdict, even after retrying a single file."""
    try:
        with Session.begin() as db:
            r = get_report(db, report_id)
            media = list(db.scalars(select(File).where(File.report_id == report_id, File.kind == 'media').order_by(File.id)))
            for f in media:
                if f.sha256 is None:
                    try:
                        with file_path(f.file_path).open('rb') as stream:
                            f.sha256 = hashlib.file_digest(stream, 'sha256').hexdigest()
                    except OSError:
                        pass  # The batch service will require manual review of missing hashes.
            payload = batch_request(r, media)
        result = await ai_client.call('/check-batch', payload)
        from backend.batch import validate_batch
        validate_batch(payload, result)
        with Session.begin() as db:
            r = get_report(db, report_id)
            r.batch_result = result.model_dump()
            r.batch_error = None
    except Exception as exc:
        error = failure_message(exc)
        with Session.begin() as db:
            r = get_report(db, report_id)
            r.batch_result = None
            r.batch_error = error


async def batch_job(report_id):
    try:
        service = await ai_client.health()
        with Session() as db:
            if service.mode != get_report(db, report_id).mode:
                raise RuntimeError('AI mode changed; create a new report')
        await run_batch(report_id)
    except Exception as exc:
        error = failure_message(exc)
        with Session.begin() as db:
            r = get_report(db, report_id)
            r.batch_error = error
    finally:
        with Session.begin() as db:
            get_report(db, report_id).status = 'completed'


@app.post('/api/reports/{report_id}/batch/retry', status_code=202)
async def retry_batch(report_id: str, tasks: BackgroundTasks):
    async with lock(report_id):
        with Session.begin() as db:
            r = get_report(db, report_id)
            if r.status != 'completed':
                raise HTTPException(409, 'Дождитесь окончания обработки материалов')
            r.status = 'analyzing'
            r.batch_result = None
            r.batch_error = None
        tasks.add_task(batch_job, report_id)
    return {'status': 'analyzing'}


@app.post('/api/reports/{report_id}/analyze', status_code=202)
async def start_analysis(report_id: str, tasks: BackgroundTasks):
    async with lock(report_id):
        with Session.begin() as db:
            r = get_report(db, report_id)
            if r.status != 'ready' or not r.confirmed:
                raise HTTPException(409, 'Сначала подтвердите критерии')
            ids = list(db.scalars(select(File.id).where(File.report_id == report_id, File.kind == 'media')))
            if not ids:
                raise HTTPException(422, 'Загрузите хотя бы один медиаматериал')
            r.status = 'analyzing'
            r.error = None
            r.batch_result = None
            r.batch_error = None
        tasks.add_task(analyze_job, report_id, ids)
    return {'status': 'analyzing'}


@app.post('/api/reports/{report_id}/materials/{file_id}/retry', status_code=202)
async def retry(report_id: str, file_id: str, tasks: BackgroundTasks):
    async with lock(report_id):
        with Session.begin() as db:
            r = get_report(db, report_id)
            f = db.get(File, file_id)
            if not f or f.report_id != report_id or f.kind != 'media':
                raise HTTPException(404, 'Материал не найден')
            if r.status != 'completed' or f.status != 'error':
                raise HTTPException(409, 'Повторить можно только ошибку завершённой проверки')
            r.status = 'analyzing'
            r.error = None
            r.batch_result = None
            r.batch_error = None
            f.status = 'pending'
            f.error = None
            f.result = None
        tasks.add_task(analyze_job, report_id, [file_id])
    return {'status': 'analyzing'}


@app.get('/api/reports/{report_id}/conclusion.pdf')
def conclusion(report_id: str):
    from backend.pdf import render_pdf
    with Session() as db:
        r = get_report(db, report_id)
        if r.status != 'completed':
            raise HTTPException(409, 'Дождитесь окончания проверки')
        data = encode_report(db, r)
    return Response(render_pdf(data), media_type='application/pdf',
                    headers={'Content-Disposition': f'attachment; filename="conclusion-{report_id}.pdf"'})


@app.get('/api/reports/{report_id}/conclusion.html')
def conclusion_html(report_id: str):
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    with Session() as db:
        r = get_report(db, report_id)
        if r.status != 'completed':
            raise HTTPException(409, 'Дождитесь окончания проверки')
        data = encode_report(db, r)
    env = Environment(loader=FileSystemLoader(Path(__file__).parent / 'templates'), autoescape=select_autoescape())
    return Response(env.get_template('conclusion.html').render(report=data), media_type='text/html')
