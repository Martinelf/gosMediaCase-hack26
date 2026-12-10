"""Durable local registry and artifacts for report batches."""
import asyncio
import hashlib
import json
import shutil
import sqlite3
import tempfile
import uuid
from pathlib import Path, PurePosixPath

from app.contracts import Batch, BatchResult, CheckResult, InputFile, MediaAnalysis
from app.checks.aggregate import aggregate
from app.logging_config import logger, request_id_context
from app.providers import ProviderError
from app.transcription import transcribe_video
from app.video_media import VideoInfo, command

VIDEO = {'.mp4', '.mov', '.webm', '.mkv'}
AUDIO = {'.wav', '.mp3', '.m4a', '.aac', '.ogg', '.flac'}
DOCUMENT = {'.pdf', '.doc', '.docx'}

def kind_for(path):
    suffix = PurePosixPath(path).suffix.lower()
    return 'video' if suffix in VIDEO else 'audio' if suffix in AUDIO else 'document' if suffix in DOCUMENT else 'unsupported'

def migrate_batch(value):
    if 'state' in value:
        state = value.pop('state')
        value['execution_status'] = 'queued' if state == 'created' else state
        period = value.pop('period', '2000-01')
        value['year'], value['month'] = map(int, period.split('-'))
        value['complete_upload'] = value.pop('complete_set', False)
    for f in value.get('files', []):
        status = f.pop('status', None)
        if status is not None:
            f['disposition'] = status if status in ('ignored', 'unsupported', 'duplicate') else 'ready'
            f['execution_status'] = {'pending': 'queued', 'not_run': 'queued', 'error': 'failed'}.get(status, status) if f['disposition'] == 'ready' else 'queued'
            f['size_bytes'] = f.pop('size', 0)
    return value

class BatchStore:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root / 'batches.sqlite3'
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS batches (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
            rows = db.execute('SELECT id,payload FROM batches').fetchall()
            for id_, payload in rows:
                value = migrate_batch(json.loads(payload))
                if value['execution_status'] == 'running':
                    value['execution_status'] = 'interrupted'
                    for f in value['files']:
                        if f['execution_status'] == 'running': f['execution_status'] = 'queued'
                db.execute('UPDATE batches SET payload=? WHERE id=?', (json.dumps(value, ensure_ascii=False), id_))

    def connect(self):
        return sqlite3.connect(self.db, timeout=30)

    def save(self, batch):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO batches VALUES (?,?)', (batch.batch_id, batch.model_dump_json()))

    def get(self, id_):
        with self.connect() as db:
            row = db.execute('SELECT payload FROM batches WHERE id=?', (id_,)).fetchone()
        return Batch.model_validate_json(row[0]) if row else None

    def folder(self, id_):
        return self.root / 'runs' / id_

    def artifact(self, batch_id, file_id):
        return self.folder(batch_id) / 'files' / file_id

    def media_path(self, batch_id, file_id):
        return self.folder(batch_id) / 'media' / (file_id + '.json')

    def save_media(self, batch_id, analysis):
        path = self.media_path(batch_id, analysis.file_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.tmp')
        tmp.write_text(analysis.model_dump_json(indent=2), encoding='utf-8')
        tmp.replace(path)

    def media(self, batch_id, file_id):
        path = self.media_path(batch_id, file_id)
        if not path.exists(): return None
        value = json.loads(path.read_text(encoding='utf-8'))
        if 'segments' in value:
            value['status'] = 'success' if value['status'] == 'completed' else value['status']
            return MediaAnalysis.from_video_result(file_id=value['file_id'], relative_path=value['relative_path'], result=value)
        return MediaAnalysis.model_validate(value)

    def save_checks(self, result):
        path = self.folder(result.batch_id) / 'checks.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.tmp')
        tmp.write_text(result.model_dump_json(indent=2), encoding='utf-8')
        tmp.replace(path)

    def result(self, batch):
        path = self.folder(batch.batch_id) / 'checks.json'
        result = BatchResult.model_validate_json(path.read_text(encoding='utf-8')) if path.exists() else BatchResult(
            batch_id=batch.batch_id, checks=[CheckResult(check_id='documents', status='not_run', reason='Проверка документов ещё не выполнена.')])
        result.batch = batch
        result.execution_status = batch.execution_status
        result.media = [x for f in batch.files if (x := self.media(batch.batch_id, f.file_id)) is not None]
        # Errors are observations of processing, never violations of the broadcaster.
        result.checks = [c for c in result.checks if c.check_id != 'processing_error']
        for f in batch.files:
            if f.disposition == 'ready' and f.execution_status in ('failed', 'partial'):
                result.checks.append(CheckResult(check_id='processing_error', status='error', reason=f.reason, object_ids=[f.file_id], error=f.error))
        for code in ('regulation', 'finance'):
            if not any(c.check_id.startswith(code) for c in result.checks):
                result.checks.append(CheckResult(check_id=code, status='not_run', reason='Проверка не выполнялась.'))
        total = sum(f.kind in ('video', 'audio') and f.disposition == 'ready' for f in batch.files)
        successful = sum(m.status == 'success' for m in result.media)
        checked = {fid for c in result.checks if c.status in ('passed', 'failed') for fid in c.object_ids}
        result.coverage.update(files_total=len(batch.files), materials_total=total, materials_processed=successful,
            checked_materials=sum(m.file_id in checked for m in result.media),
            complete_upload=batch.complete_upload, all_files_processed=batch.all_files_processed,
            checks_total=len(result.checks), checks_executed=sum(c.status not in ('not_run', 'error') for c in result.checks))
        result.limitations = ['Нормативная и финансовая проверки не выполнялись.', 'Факт эфира без внешнего источника не подтверждён.']
        if not batch.complete_upload: result.limitations.append('Полнота комплекта за период не подтверждена.')
        result.issues = [c for c in result.checks if c.status in ('failed', 'needs_review', 'error')]
        return aggregate(result)

class BatchRunner:
    def __init__(self, store, settings, videos, client):
        self.store, self.settings, self.videos, self.client = store, settings, videos, client
        self.tasks = {}
        self.current = {}

    def start(self, batch, request_id):
        if batch.batch_id in self.tasks and not self.tasks[batch.batch_id].done():
            raise ValueError('Проверка уже выполняется.')
        if batch.execution_status == 'running':
            raise ValueError('Проверка уже выполняется.')
        batch.execution_status = 'running'
        batch.all_files_processed = False
        self.store.save(batch)
        self.tasks[batch.batch_id] = asyncio.create_task(self.run(batch.batch_id, request_id))

    async def cancel(self, batch_id):
        task = self.tasks.get(batch_id)
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return self.store.get(batch_id)

    async def close(self):
        tasks = [t for t in self.tasks.values() if not t.done()]
        for task in tasks: task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def run(self, batch_id, request_id):
        token = request_id_context.set(request_id)
        try:
            batch = self.store.get(batch_id)
            for file in batch.files:
                if file.kind not in ('audio','video','document') or file.disposition != 'ready' or file.execution_status == 'completed':
                    continue
                file.execution_status, file.reason, file.error = 'running', '', None
                self.store.save(batch)
                try:
                    if file.kind == 'document':
                        from .checks import process_input_document
                        document = await asyncio.to_thread(process_input_document, self.store, batch, file, self.settings)
                        file.execution_status = 'completed' if document.get('status') == 'success' else 'partial'
                        file.reason = '' if file.execution_status == 'completed' else 'Не все страницы документа распознаны.'
                        self.store.save(batch)
                        continue
                    analysis = await self.process(batch_id, file, request_id)
                    file.execution_status = {'success': 'completed', 'error': 'failed'}.get(analysis.status, analysis.status)
                    file.reason = (analysis.error or {}).get('message', '')
                    self.store.save_media(batch_id, analysis)
                except asyncio.CancelledError:
                    file.execution_status = 'queued'
                    self.store.save(batch)
                    raise
                except Exception as exc:
                    logger.exception('batch.media_failed', extra={'fields': {'batch_id':batch_id, 'file_id':file.file_id, 'stage':'media'}})
                    message = exc.message if isinstance(exc, ProviderError) else 'Техническая ошибка обработки; подробности в журнале.'
                    code = exc.code if isinstance(exc, ProviderError) else 'media_error'
                    file.execution_status, file.reason = 'failed', message
                    file.error = {'code': getattr(exc, 'code', code), 'message': message, 'request_id': request_id}
                    if file.kind != 'document':
                        self.store.save_media(batch_id, MediaAnalysis(file_id=file.file_id, relative_path=file.relative_path, status='error', error=file.error))
                self.store.save(batch)
            from .checks import check_batch
            self.store.save_checks(await check_batch(self.store, batch, self.videos.provider, self.settings))
            batch.all_files_processed = not any(f.disposition == 'unsupported' for f in batch.files) and all(f.execution_status == 'completed' for f in batch.files if f.disposition == 'ready')
            batch.execution_status = 'partial' if any(f.execution_status in ('failed','partial','queued') for f in batch.files if f.disposition == 'ready') else 'completed'
            self.store.save(batch)
        except asyncio.CancelledError:
            batch = self.store.get(batch_id)
            batch.execution_status = 'interrupted' if getattr(self, 'closing', False) else 'cancelled'
            self.store.save(batch)
            raise
        except Exception:
            logger.exception('batch.checks_failed', extra={'fields': {'batch_id': batch_id}})
            batch = self.store.get(batch_id)
            batch.execution_status = 'failed'
            self.store.save(batch)
            self.store.save_checks(BatchResult(batch_id=batch_id, checks=[CheckResult(check_id='batch_error', status='error', reason='Ошибка выполнения проверок; подробности в журнале.', request_id=request_id)]))
        finally:
            request_id_context.reset(token)

    async def process(self, batch_id, file, request_id):
        path = self.store.artifact(batch_id, file.file_id)
        if file.kind == 'audio':
            out, _ = await command(self.settings.ffprobe_path, ['-v','error','-protocol_whitelist','file,pipe',
                '-show_entries','format=duration:stream=codec_type','-of','json',str(path)], self.settings.video_media_timeout_seconds)
            data = json.loads(out)
            duration = float(data['format']['duration'])
            if duration <= 0 or duration > self.settings.video_max_duration_seconds:
                raise ProviderError('audio_duration', 'Недопустимая длительность аудио.', 422)
            if not any(s.get('codec_type') == 'audio' for s in data['streams']):
                raise ProviderError('invalid_audio', 'Аудиодорожка не найдена.', 422)
            with tempfile.TemporaryDirectory(prefix='batch-audio-') as tmp:
                transcript = await transcribe_video(path, VideoInfo(duration,0,0,0,has_audio=True), Path(tmp), self.settings, self.client)
            status = 'success' if transcript.status in ('success','empty') else 'error'
            return MediaAnalysis(file_id=file.file_id, relative_path=file.relative_path, duration_seconds=duration,
                transcription=transcript.model_dump(mode='json'), transcript=transcript.text,
                transcript_segments=[{**x.model_dump(), 'file_id': file.file_id, 'segment_id': f'{file.file_id}:speech:{i}'} for i, x in enumerate(transcript.segments)], status=status,
                error=None if status == 'success' else {'code':'asr_error','message':'; '.join(transcript.warnings),'request_id':request_id})
        job = self.videos.reserve('batch:' + batch_id, request_id)
        from app.video_models import VideoSegment, VideoTranscript
        existing = self.store.media(batch_id, file.file_id)
        if existing:
            job.cached_segments = {(s['start_seconds'], s['end_seconds']): VideoSegment.model_validate(s) for s in existing.frame_segments if s.get('status') == 'success'}
            if existing.transcription:
                job.cached_transcript = VideoTranscript.model_validate(existing.transcription)
        def checkpoint(stage, value, duration):
            saved = self.store.media(batch_id, file.file_id) or MediaAnalysis(file_id=file.file_id, relative_path=file.relative_path, status='partial')
            saved.duration_seconds = duration
            if stage == 'segment':
                saved.frame_segments = [s for s in saved.frame_segments if (s['start_seconds'],s['end_seconds']) != (value.start_seconds,value.end_seconds)]
                saved.frame_segments.append(value.model_dump(mode='json'))
                saved.frame_segments.sort(key=lambda s: s['start_seconds'])
            else:
                saved.transcription = value.model_dump(mode='json')
                saved.transcript = value.text
                saved.transcript_segments = [{**x.model_dump(), 'file_id': file.file_id, 'segment_id': f'{file.file_id}:speech:{i}'} for i, x in enumerate(value.segments)]
            self.store.save_media(batch_id, saved)
        job.checkpoint = checkpoint
        try:
            await asyncio.to_thread(shutil.copyfile, path, Path(job.directory.name) / 'input.bin')
            self.videos.start(job)
            await job.task
            if not job.result:
                err = job.error or {'code':'video_error','message':'Ошибка обработки видео.'}
                return MediaAnalysis(file_id=file.file_id, relative_path=file.relative_path, status='error', error={**err,'request_id':request_id})
            result = job.result
            status = 'success' if job.status == 'completed' else 'partial'
            analysis = MediaAnalysis.from_video_result(file_id=file.file_id, relative_path=file.relative_path,
                sha256=file.sha256, result=result)
            if status == 'partial':
                analysis.error = {'code': 'media_partial', 'message': 'Часть медиаанализа не выполнена.', 'request_id': request_id}
            return analysis
        finally:
            if job.task and not job.task.done():
                await self.videos.cancel(job)
            await self.videos.discard(job)
