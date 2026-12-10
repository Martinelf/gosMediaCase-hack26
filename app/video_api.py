import asyncio
import json
import tempfile
import hashlib
from pathlib import Path
import time
import uuid

from fastapi import HTTPException, Request, Response
from starlette.requests import ClientDisconnect

from .providers import ProviderError
from .video_media import media_ready
from .video_models import VideoJobStatus
from .sber_comparison import ComparisonStore, MODELS, SberVisionClient, now_utc
from .video_media import load_frame, prepare_video
from .logging_config import logger


VIDEO_TYPES = {'video/mp4', 'video/quicktime', 'video/webm', 'video/x-matroska', 'application/octet-stream'}


def register_video_routes(app, settings, configured):
    comparison_store = ComparisonStore()

    def public_rows(rows):
        return [{key: row[key] for key in ('comparison_id', 'created_at', 'video_name',
            'interval_index', 'start_seconds', 'end_seconds', 'frame_times', 'model_id',
            'model_name', 'status', 'duration_ms', 'input_tokens', 'output_tokens', 'response', 'error')}
            for row in rows]

    @app.get('/api/model-comparisons')
    async def comparison_history(request: Request):
        service_token = settings.service_token.get_secret_value()
        owner = hashlib.sha256((service_token + ':' + (request.client.host if request.client else '')).encode()).hexdigest()
        rows = await asyncio.to_thread(comparison_store.latest, owner)
        for row in rows:
            row['frame_times'] = json.loads(row['frame_times'])
        return {'results': public_rows(rows)}

    @app.post('/api/model-comparisons')
    async def compare_models(request: Request, name: str = 'video'):
        if not settings.sber_auth_key.get_secret_value():
            raise ProviderError('sber_not_configured', 'Добавьте SBER_AUTH_KEY в .env.', 503)
        if not media_ready(settings):
            raise ProviderError('video_tools_missing', 'Для видео установите FFmpeg и ffprobe и добавьте их в PATH.', 503)
        if request.headers.get('content-type', '').split(';')[0].lower() not in VIDEO_TYPES:
            raise HTTPException(415, 'Ожидается видео MP4, MOV, WEBM или MKV в теле запроса, без multipart.')
        safe_name = Path(name.replace('\\', '/')).name[:255] or 'video'
        comparison_id, created_at = uuid.uuid4().hex, now_utc()
        service_token = settings.service_token.get_secret_value()
        owner = hashlib.sha256((service_token + ':' + (request.client.host if request.client else '')).encode()).hexdigest()
        manager = app.state.video_jobs
        await asyncio.wait_for(manager.slots.acquire(), settings.max_queue_wait_seconds)
        try:
            with tempfile.TemporaryDirectory(prefix='visual-compare-') as temp_name:
                directory = Path(temp_name)
                video_path = directory / 'input.bin'
                size = 0
                with video_path.open('wb') as output:
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > settings.video_max_upload_mb * 1024 * 1024:
                            raise HTTPException(413, 'Превышен допустимый размер видео.')
                        await asyncio.to_thread(output.write, chunk)
                if not size:
                    raise HTTPException(422, 'Видеофайл пуст.')
                _, _, intervals = await prepare_video(video_path, directory, settings)
                client = SberVisionClient(settings, app.state.http_client)
                rows = []
                for index, interval in enumerate(intervals):
                    frames = [(frame.time, await asyncio.to_thread(load_frame, frame))
                              for frame in interval.frames]
                    ids = []
                    upload_error = ''
                    try:
                        ids = await client.upload_frames(frames)
                    except Exception as exc:
                        upload_error = str(exc) if isinstance(exc, RuntimeError) else 'Не удалось загрузить кадры в GigaChat.'
                        logger.warning('sber_comparison.upload_failed', exc_info=True)
                    labels = [timestamp for timestamp, _ in frames]
                    try:
                        for model_id, model_name, supports_vision in MODELS:
                            started = time.monotonic()
                            if not supports_vision:
                                answer = {'status': 'unsupported', 'response': '',
                                    'error': 'Вход изображений не заявлен для этой модели в документации GigaChat API.',
                                    'duration_ms': 0, 'input_tokens': None, 'output_tokens': None}
                            elif upload_error:
                                answer = {'status': 'error', 'response': '', 'error': upload_error,
                                          'duration_ms': 0, 'input_tokens': None, 'output_tokens': None}
                            else:
                                try:
                                    answer = await client.describe(model_id, frames, ids,
                                                                   interval.start, interval.end)
                                except Exception as exc:
                                    answer = {'status': 'error', 'response': '',
                                        'error': str(exc) if isinstance(exc, RuntimeError) else 'Ошибка вызова GigaChat.',
                                        'duration_ms': int((time.monotonic()-started)*1000),
                                        'input_tokens': None, 'output_tokens': None}
                                    logger.warning('sber_comparison.model_failed', extra={'fields': {
                                        'model': model_id, 'interval_index': index}}, exc_info=True)
                            rows.append({'comparison_id': comparison_id, 'owner': owner,
                                'created_at': created_at, 'video_name': safe_name, 'interval_index': index,
                                'start_seconds': round(interval.start, 4), 'end_seconds': round(interval.end, 4),
                                'frame_times': json.dumps(labels), 'model_id': model_id, 'model_name': model_name,
                                **answer})
                    finally:
                        await client.delete_files(ids)
                await asyncio.to_thread(comparison_store.save, owner, safe_name, rows)
                result_rows = [{**row, 'frame_times': json.loads(row['frame_times'])} for row in rows]
                return {'comparison_id': comparison_id, 'intervals': len(intervals),
                        'results': public_rows(result_rows)}
        finally:
            manager.slots.release()

    @app.post('/api/videos', status_code=202, response_model=VideoJobStatus, openapi_extra={
        'requestBody': {'required': True, 'content': {'application/octet-stream': {
            'schema': {'type': 'string', 'format': 'binary'}}}}})
    async def upload_video(request: Request):
        if not configured:
            raise ProviderError('not_configured', 'Для анализа видео настройте API-ключ Яндекса и каталог.', 503)
        if not media_ready(settings):
            raise ProviderError('video_tools_missing', 'Для видео установите FFmpeg и ffprobe и добавьте их в PATH.', 503)
        if request.headers.get('content-type', '').split(';')[0].lower() not in VIDEO_TYPES:
            raise HTTPException(415, 'Ожидается видео MP4, MOV, WEBM или MKV в теле запроса, без multipart.')
        manager = app.state.video_jobs
        job = manager.reserve(request.state.principal, request.state.request_id)
        try:
            size = 0
            with (Path(job.directory.name) / 'input.bin').open('wb') as output:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > settings.video_max_upload_mb * 1024 * 1024:
                        raise HTTPException(413, 'Превышен допустимый размер видео.')
                    # Disk writes are small and bounded by transport chunks; the video is never buffered in RAM.
                    await asyncio.to_thread(output.write, chunk)
            if not size:
                raise HTTPException(422, 'Видеофайл пуст.')
            logger.info('video.uploaded', extra={'fields': {'job_id': job.id, 'uploaded_bytes': size}})
            manager.start(job)
            return job.snapshot()
        except BaseException as exc:
            await manager.discard(job)
            if isinstance(exc, ClientDisconnect):
                raise HTTPException(400, 'Загрузка видео прервана.') from exc
            raise

    @app.get('/api/videos/{job_id}', response_model=VideoJobStatus)
    async def video_status(job_id: str, request: Request):
        job = app.state.video_jobs.get(job_id, request.state.principal)
        if not job:
            raise HTTPException(404, 'Задача не найдена или срок хранения результата истёк.')
        return job.snapshot()

    @app.delete('/api/videos/{job_id}', response_model=VideoJobStatus)
    async def cancel_video(job_id: str, request: Request):
        job = app.state.video_jobs.get(job_id, request.state.principal)
        if not job:
            raise HTTPException(404, 'Задача не найдена или срок хранения результата истёк.')
        return await app.state.video_jobs.cancel(job)

    def finished(job_id: str, request: Request):
        job = app.state.video_jobs.get(job_id, request.state.principal)
        if not job:
            raise HTTPException(404, 'Задача не найдена или срок хранения результата истёк.')
        if not job.result:
            raise HTTPException(409, 'Результат ещё не готов.')
        return job.result

    @app.get('/api/videos/{job_id}/description')
    async def download_description(job_id: str, request: Request, format: str = 'md'):
        """Описание по интервалам отдельным файлом: Markdown или JSON."""
        if format not in {'md', 'json'}:
            raise HTTPException(422, 'format: md или json.')
        result = finished(job_id, request)
        if format == 'md':
            content = result.description + '\n'
            return file_response(content, 'text/markdown; charset=utf-8', 'video-description.md')
        payload = result.model_dump(mode='json', exclude={'transcription', 'files'})
        return file_response(json.dumps(payload, ensure_ascii=False, indent=2), 'application/json',
                             'video-description.json')

    @app.get('/api/videos/{job_id}/transcript')
    async def download_transcript(job_id: str, request: Request, format: str = 'txt'):
        """Полная речь всего ролика: TXT без сокращений или JSON с таймкодами."""
        if format not in {'txt', 'json'}:
            raise HTTPException(422, 'format: txt или json.')
        transcript = finished(job_id, request).transcription
        if format == 'json':
            return file_response(transcript.model_dump_json(indent=2), 'application/json', 'video-transcript.json')
        text = transcript.text or transcript.timeline or '\n'.join(transcript.warnings) or 'Транскрипт пуст.'
        return file_response(text + '\n', 'text/plain; charset=utf-8', 'video-transcript.txt')


def file_response(content: str, media_type: str, filename: str):
    return Response(content=content, media_type=media_type,
                    headers={'content-disposition': f'attachment; filename="{filename}"'})
