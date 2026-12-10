from contextlib import asynccontextmanager
import httpx
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from .config import ROOT, Settings
from .logging_config import configure_logging, logger
from .middleware import RequestGate
from .providers import Provider, ProviderError, YandexProvider
from .video_api import register_video_routes
from .video_media import media_ready
from .video_service import VideoJobs
from .batches.service import BatchStore, BatchRunner
from .batches.api import register_batch_routes
from .folder_checks import register_folder_routes


def create_app(settings: Settings | None = None, provider: Provider | None = None,
               http: httpx.AsyncClient | None = None) -> FastAPI:
    settings = settings or Settings()
    @asynccontextmanager
    async def lifespan(app):
        configure_logging(settings)
        client = http or httpx.AsyncClient(follow_redirects=False)
        upstream = provider or YandexProvider(settings, client)
        app.state.http_client = client
        app.state.video_jobs = VideoJobs(settings, upstream, client)
        app.state.batch_store = BatchStore(settings.batch_runtime)
        app.state.batch_runner = BatchRunner(app.state.batch_store, settings, app.state.video_jobs, client)
        try:
            yield
        finally:
            app.state.batch_runner.closing = True
            await app.state.batch_runner.close()
            await app.state.video_jobs.close()
            if http is None:
                await client.aclose()

    app = FastAPI(title='Описание видео', version='0.1.0', lifespan=lifespan)
    app.add_middleware(RequestGate, settings=settings)

    def error_response(request, status, code, message, details=None):
        error = {'code': code, 'message': message}
        if details:
            error['details'] = details
        return JSONResponse({'status': 'error', 'error': error,
                             'request_id': request.state.request_id}, status_code=status)

    @app.exception_handler(ProviderError)
    async def provider_error(request, exc):
        logger.error('request.provider_error', extra={'fields': {
            'error_code': exc.code, 'error_message': exc.message, 'details': exc.details}},
            exc_info=(type(exc), exc, exc.__traceback__))
        return error_response(request, exc.status, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return error_response(request, 422, 'validation_error', 'Проверьте параметры запроса.')

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, exc):
        return error_response(request, exc.status_code, 'invalid_request', str(exc.detail))

    @app.exception_handler(Exception)
    async def unexpected_error(request, exc):
        logger.error('request.internal_error', exc_info=(type(exc), exc, exc.__traceback__))
        # Detailed errors go to the redacted server log, never the API response.
        return error_response(request, 500, 'internal_error', 'Не удалось обработать запрос.')

    @app.get('/health/live')
    async def live():
        return {'status': 'ok'}

    @app.get('/health/ready')
    async def ready():
        configured = settings.configured or provider is not None
        return JSONResponse({'configured': configured, 'credentials_verified': False,
            'sber_configured': bool(settings.sber_auth_key.get_secret_value()),
            'video_available': media_ready(settings),
            'video_max_upload_mb': settings.video_max_upload_mb,
            'video_max_duration_seconds': settings.video_max_duration_seconds,
            'transcription_enabled': settings.asr_enabled,
            'transcription_service': settings.asr_service_url if settings.asr_enabled else '',
            'request_timeout_seconds': settings.request_timeout_seconds}, status_code=200 if configured else 503)

    @app.get('/api/config')
    async def public_config():
        return {'configured': settings.configured or provider is not None,
                'sber_configured': bool(settings.sber_auth_key.get_secret_value()),
                'transcription': settings.asr_enabled,
                'video_max_upload_mb': settings.video_max_upload_mb,
                'video_max_duration_seconds': settings.video_max_duration_seconds}

    @app.get('/', include_in_schema=False)
    async def batch_page():
        return FileResponse(ROOT / 'static' / 'batch.html')

    @app.get('/video', include_in_schema=False)
    async def video_page():
        return FileResponse(ROOT / 'static' / 'video.html')

    register_video_routes(app, settings, settings.configured or provider is not None)
    register_folder_routes(app, settings)
    register_batch_routes(app, settings)
    app.mount('/static', StaticFiles(directory=ROOT / 'static'), name='static')
    return app


app = create_app()
