"""HTTP API for durable batches; file bodies are streamed independently."""
import asyncio
import hashlib
import json
import re
import uuid
from pathlib import PurePosixPath
from fastapi import HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from app.contracts import Batch, InputFile
from app.batches.service import kind_for
from app.reporting.pdf import render_pdf

class CreateBatch(BaseModel):
    period: str = Field(pattern=r'^\d{4}-(0[1-9]|1[0-2])$')
    complete_set: bool = False

    @field_validator('period')
    @classmethod
    def valid_period(cls, value):
        from datetime import date
        date.fromisoformat(value + '-01')
        return value

class BindingDecision(BaseModel):
    file_id: str
    row_id: str | None = None

def register_batch_routes(app, settings):
    def get(id):
        batch = app.state.batch_store.get(id)
        if not batch: raise HTTPException(404, 'Пакет не найден.')
        return batch

    @app.post('/api/batches', status_code=201)
    async def create(payload: CreateBatch):
        batch = Batch(batch_id=uuid.uuid4().hex, year=int(payload.period[:4]), month=int(payload.period[5:]), complete_upload=payload.complete_set)
        app.state.batch_store.save(batch)
        return batch

    @app.get('/api/batches/{batch_id}')
    async def status(batch_id: str):
        return app.state.batch_store.result(get(batch_id))

    @app.post('/api/batches/{batch_id}/files', status_code=201)
    async def upload(batch_id: str, request: Request, path: str, category: str):
        batch = get(batch_id)
        if batch.execution_status != 'queued': raise HTTPException(409, 'Загрузка закрыта после запуска проверки.')
        if category not in ('project','materials'): raise HTTPException(422, 'Неизвестная категория файла.')
        normalized = path.replace('\\', '/')
        parts = normalized.split('/')
        if not normalized or normalized.startswith('/') or any(p in ('','.', '..') for p in parts) or any(ord(c)<32 for c in normalized) or len(normalized)>1024:
            raise HTTPException(422, 'Некорректный относительный путь.')
        id = uuid.uuid4().hex
        kind = kind_for(normalized)
        ignored = PurePosixPath(normalized).name.startswith('~$')
        record = InputFile(file_id=id, relative_path=normalized, category=category, kind=kind)
        target = app.state.batch_store.artifact(batch_id, id)
        target.parent.mkdir(parents=True, exist_ok=True)
        digest, size = hashlib.sha256(), 0
        try:
            with target.open('wb') as stream:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > settings.video_max_upload_mb * 1024 * 1024: raise HTTPException(413, 'Превышен размер файла.')
                    digest.update(chunk)
                    await asyncio.to_thread(stream.write, chunk)
            if not size: raise HTTPException(422, 'Файл пуст.')
            record.size_bytes, record.sha256 = size, digest.hexdigest()
            duplicate = next((f for f in batch.files if f.sha256 == record.sha256 and f.disposition != 'ignored'), None)
            if ignored: record.disposition, record.reason = 'ignored', 'Временный файл Office.'
            elif kind == 'unsupported': record.disposition, record.reason = 'unsupported', 'Неподдерживаемый тип файла.'
            elif duplicate: record.disposition, record.reason, record.duplicate_of = 'duplicate', 'Совпадает по SHA-256.', duplicate.file_id
            batch.files.append(record)
            app.state.batch_store.save(batch)
            return record
        except BaseException:
            target.unlink(missing_ok=True)
            raise

    @app.post('/api/batches/{batch_id}/start', status_code=202)
    async def start(batch_id: str, request: Request):
        batch = get(batch_id)
        if not batch.files: raise HTTPException(422, 'Добавьте файлы.')
        try: app.state.batch_runner.start(batch, request.state.request_id)
        except ValueError as exc: raise HTTPException(409, str(exc)) from exc
        return batch

    @app.post('/api/batches/{batch_id}/cancel')
    async def cancel(batch_id: str):
        get(batch_id)
        return await app.state.batch_runner.cancel(batch_id)

    @app.post('/api/batches/{batch_id}/retry', status_code=202)
    async def retry(batch_id: str, request: Request):
        batch = get(batch_id)
        if batch.execution_status == 'running': raise HTTPException(409, 'Проверка уже выполняется.')
        if batch.execution_status != 'failed' and not any(f.disposition == 'ready' and f.execution_status in ('failed','partial','queued') for f in batch.files): raise HTTPException(409, 'Нет доступных для повтора этапов.')
        app.state.batch_runner.start(batch, request.state.request_id)
        return batch

    @app.post('/api/batches/{batch_id}/matches')
    async def confirm_binding(batch_id: str, payload: BindingDecision, request: Request):
        from app.matching import confirm_match
        batch = get(batch_id)
        if batch.execution_status == 'running': raise HTTPException(409, 'Проверка уже выполняется.')
        result = app.state.batch_store.result(batch)
        try:
            proposal = confirm_match({'matches': [m.model_dump() for m in result.matches]},
                file_id=payload.file_id, row_id=payload.row_id, actor='operator', confirmed=payload.row_id is not None,
                valid_row_ids={r.row_id for c in result.certificates for r in c.rows if r.row_id})
        except (KeyError, ValueError) as exc:
            raise HTTPException(422, 'Файл или строка справки не найдены.') from exc
        from app.contracts import MaterialMatch
        result.matches = [MaterialMatch.model_validate(m) for m in proposal['matches']]
        app.state.batch_store.save_checks(result)
        app.state.batch_runner.start(batch, request.state.request_id)
        return batch

    @app.get('/api/batches/{batch_id}/result.json')
    async def result_json(batch_id: str):
        result = app.state.batch_store.result(get(batch_id))
        content = result.model_dump_json(indent=2)
        folder = app.state.batch_store.folder(batch_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'result.json').write_text(content, encoding='utf-8')
        return Response(content, media_type='application/json', headers={'Content-Disposition':'attachment; filename="result.json"'})

    @app.get('/api/batches/{batch_id}/report.pdf')
    async def pdf(batch_id: str):
        content = await asyncio.to_thread(render_pdf, app.state.batch_store.result(get(batch_id)))
        folder = app.state.batch_store.folder(batch_id)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'report.pdf').write_bytes(content)
        return Response(content, media_type='application/pdf', headers={'Content-Disposition':'attachment; filename="report.pdf"'})

    @app.get('/api/batches/{batch_id}/files/{file_id}/transcript')
    async def transcript(batch_id: str, file_id: str, format: str = 'txt'):
        get(batch_id)
        if not re.fullmatch(r'[0-9a-f]{32}',file_id): raise HTTPException(404, 'Файл не найден.')
        media = app.state.batch_store.media(batch_id, file_id)
        if not media or not media.transcription: raise HTTPException(404, 'Транскрипт недоступен.')
        if format == 'json':
            return Response(json.dumps(media.transcription, ensure_ascii=False, indent=2), media_type='application/json', headers={'Content-Disposition':'attachment; filename="transcript.json"'})
        if format != 'txt': raise HTTPException(422, 'Допустимы txt и json.')
        return Response(media.transcription.get('text',''), media_type='text/plain; charset=utf-8', headers={'Content-Disposition':'attachment; filename="transcript.txt"'})
