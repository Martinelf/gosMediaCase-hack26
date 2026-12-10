import asyncio
from pathlib import Path

from fastapi import HTTPException, Request
from starlette.requests import ClientDisconnect

from .logging_config import logger
from .providers import ProviderError
from .video_media import media_ready
from .video_models import VideoJobStatus


VIDEO_TYPES = {'video/mp4', 'video/quicktime', 'video/webm', 'video/x-matroska', 'application/octet-stream'}


def register_video_routes(app, settings, configured):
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
