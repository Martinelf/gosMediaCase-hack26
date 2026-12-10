from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import asyncio
import hmac
import logging
import os
import re
import time
from logging.handlers import RotatingFileHandler
from app.logging_config import SafeJSONFormatter, request_id_context
import shutil
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from .config import Settings, load_settings
from .models import TranscribeResponse
from .service import TranscriptionService
from .utils import ProcessingError


def create_app(settings: Settings | None = None):
    service = TranscriptionService(settings or load_settings())
    @asynccontextmanager
    async def lifespan(app):
        log_path = Path(os.getenv('ASR_LOG_FILE', str(Path(__file__).resolve().parent.parent / 'runtime/logs/asr.log')))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(log_path, maxBytes=100_000_000, backupCount=10, encoding='utf-8')
        handler.setFormatter(SafeJSONFormatter([service.settings.transcribe_token]))
        asr_logger = logging.getLogger('asr')
        asr_logger.setLevel(logging.INFO)
        asr_logger.addHandler(handler)
        await run_in_threadpool(service.asr.load)
        try:
            yield
        finally:
            asr_logger.removeHandler(handler)
            handler.close()
    app = FastAPI(title='GigaAM: полная транскрибация', version='0.1.0', lifespan=lifespan)
    app.state.service = service

    @app.middleware('http')
    async def log_request(request, call_next):
        incoming = request.headers.get('x-request-id', '')
        request_id = incoming if re.fullmatch(r'[A-Za-z0-9._-]{1,128}', incoming) else '-'
        context = request_id_context.set(request_id)
        started = time.monotonic()
        try:
            response = await call_next(request)
            logging.getLogger('asr').info('asr.request_completed', extra={'fields': {
                'stage': 'transcription', 'model': service.settings.asr_model,
                'http_status': response.status_code, 'duration_ms': int((time.monotonic()-started)*1000)}})
            return response
        except Exception:
            logging.getLogger('asr').exception('asr.request_failed')
            raise
        finally:
            request_id_context.reset(context)

    @app.exception_handler(ProcessingError)
    async def processing(request, exc):
        return JSONResponse(status_code=422, content={'detail': str(exc)})

    @app.get('/health')
    def health():
        return {'status': 'ok', 'asr_loaded': service.asr.model is not None}

    @app.get('/ready')
    def ready():
        loaded = service.asr.model is not None
        tools = bool(shutil.which(service.settings.ffmpeg) and shutil.which(service.settings.ffprobe))
        return JSONResponse(status_code=200 if loaded and tools else 503, content={
            'ready': loaded and tools, 'asr_loaded': loaded, 'asr_error': service.asr.error,
            'model': service.settings.asr_model, 'local_only': service.settings.asr_local_only})

    @app.post('/transcribe', response_model=TranscribeResponse)
    async def transcribe(request: Request):
        """Служебная расшифровка аудио/видео для сервиса описания видеоряда.

        Тело запроса — сам файл (application/octet-stream), без multipart и без
        путей внутри storage: видео-сервис присылает уже извлечённую дорожку.
        """
        token = service.settings.transcribe_token
        if token and not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + token):
            raise HTTPException(401, 'Нужен служебный токен AI_TRANSCRIBE_TOKEN.')
        limit = service.settings.transcribe_max_bytes
        with TemporaryDirectory(prefix='ai-transcribe-') as tmp:
            path = Path(tmp) / 'audio.bin'
            size = 0
            with path.open('wb') as output:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > limit:
                        raise HTTPException(413, 'Аудиофайл превышает допустимый размер.')
                    # Chunks are transport-sized, the file is never buffered in RAM.
                    await asyncio.to_thread(output.write, chunk)
            if not size:
                raise HTTPException(422, 'Пустой запрос: пришлите аудиофайл в теле.')
            # GigaAM inference is blocking and serialised by its own lock.
            return await run_in_threadpool(service.transcribe_file, path)

    return app


app = create_app()
