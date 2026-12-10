import asyncio
import hashlib
import hmac
import json
import secrets
import time
import uuid
from collections import OrderedDict, deque
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import TypeAdapter, ValidationError
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import ROOT, Settings
from .images import InvalidImage, prepare_image
from .logging_config import configure_logging, logger, protect_text, request_id_context, sensitive_text_context
from .models import AnalysisResult, HistoryTurn
from .providers import Provider, ProviderError, YandexProvider
from .service import AnalysisService
from .video_api import register_video_routes
from .video_media import media_ready
from .video_service import VideoJobs


class RequestGate:
    """Reject unauthorized, oversized and excessive requests before multipart parsing."""
    def __init__(self, app, settings: Settings):
        self.app, self.settings = app, settings
        self.buckets = OrderedDict()
        self.salt = secrets.token_bytes(32)

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        request_token = request_id_context.set(str(uuid.uuid4()))
        privacy_token = sensitive_text_context.set(())
        started = time.monotonic()
        status = 499

        async def observed_send(message):
            nonlocal status
            if message['type'] == 'http.response.start':
                status = message['status']
            await send(message)

        try:
            return await self._handle_request(scope, receive, observed_send)
        except Exception:
            status = 500
            logger.exception('request.unhandled_error')
            raise
        finally:
            path = scope.get('path', '')
            known_paths = {'/api/analyze', '/api/config', '/health/live', '/health/ready', '/', '/docs', '/openapi.json'}
            route = path if path in known_paths else ('/api/videos/{job_id}' if path.startswith('/api/videos/') else '/api/videos' if path == '/api/videos' else '/static/*' if path.startswith('/static/') else '[unmatched]')
            logger.info('request.completed', extra={'fields': {
                'method': scope.get('method', ''), 'route': route, 'http_status': status,
                'duration_ms': int((time.monotonic() - started) * 1000)}})
            sensitive_text_context.reset(privacy_token)
            request_id_context.reset(request_token)

    async def _handle_request(self, scope, receive, send):
        request_id = request_id_context.get()
        scope.setdefault('state', {})['request_id'] = request_id
        headers = dict(scope.get('headers', []))
        if scope['path'].startswith('/api/'):
            origin = headers.get(b'origin')
            host_header = headers.get(b'host', b'')
            if origin and origin not in (b'http://' + host_header, b'https://' + host_header):
                return await self.error(scope, receive, send, 403, 'origin_not_allowed',
                                        'Запрос с другого сайта запрещён.', request_id)
            token = self.settings.service_token.get_secret_value()
            expected = ('Bearer ' + token).encode()
            if token and not hmac.compare_digest(headers.get(b'authorization', b''), expected):
                return await self.error(scope, receive, send, 401, 'unauthorized', 'Нужен токен доступа.', request_id)
            host = (scope.get('client') or ('unknown', 0))[0]
            principal = hashlib.sha256(self.salt + host.encode()).hexdigest()
            scope['state']['principal'] = principal
            now = time.monotonic()
            for key in list(self.buckets):
                bucket = self.buckets[key]
                while bucket and bucket[0] <= now - 60:
                    bucket.popleft()
                if not bucket:
                    del self.buckets[key]
            bucket = self.buckets.setdefault(principal, deque())
            if len(bucket) >= self.settings.rate_limit_per_minute or len(self.buckets) > 10000:
                return await self.error(scope, receive, send, 429, 'rate_limit',
                                        'Слишком много запросов. Повторите через минуту.', request_id)
            bucket.append(now)
            is_video = scope['path'] == '/api/videos' and scope.get('method') == 'POST'
            limit = (self.settings.video_max_upload_mb if is_video else self.settings.max_upload_mb) * 1024 * 1024 + 65536
            try:
                length = int(headers.get(b'content-length', b'0'))
                if length < 0 or length > limit:
                    raise ValueError()
            except ValueError:
                return await self.error(scope, receive, send, 413, 'request_too_large',
                                        'Превышен допустимый размер запроса.', request_id)
            if is_video:
                size = 0
                async def limited_receive():
                    nonlocal size
                    message = await receive()
                    size += len(message.get('body', b''))
                    if size > limit:
                        raise HTTPException(413, 'Превышен допустимый размер видео.')
                    return message
                return await self.app(scope, limited_receive, self.secure_send(send, request_id))
            # Buffer once in memory, bounding even chunked requests without Content-Length.
            chunks, size = [], 0
            while True:
                message = await receive()
                if message['type'] == 'http.disconnect':
                    return
                chunk = message.get('body', b'')
                size += len(chunk)
                if size > limit:
                    return await self.error(scope, receive, send, 413, 'request_too_large',
                                            'Превышен допустимый размер запроса.', request_id)
                chunks.append(chunk)
                if not message.get('more_body', False):
                    break
            body, consumed = b''.join(chunks), False

            async def replay():
                nonlocal consumed
                if not consumed:
                    consumed = True
                    return {'type': 'http.request', 'body': body, 'more_body': False}
                return await receive()

            return await self.app(scope, replay, self.secure_send(send, request_id))
        return await self.app(scope, receive, self.secure_send(send, request_id))

    @staticmethod
    def secure_send(send, request_id):
        async def wrapped(message):
            if message['type'] == 'http.response.start':
                message['headers'] = list(message.get('headers', [])) + [
                    (b'x-request-id', request_id.encode()), (b'x-content-type-options', b'nosniff'),
                    (b'cache-control', b'no-store'), (b'referrer-policy', b'no-referrer'),
                    (b'permissions-policy', b'camera=(self), microphone=(), geolocation=()'),
                    (b'content-security-policy', b"default-src 'self'; img-src 'self' blob: data:; style-src 'self'; script-src 'self'; connect-src 'self'; media-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")]
            await send(message)
        return wrapped

    async def error(self, scope, receive, send, status, code, message, request_id):
        response = JSONResponse({'status': 'error', 'error': {'code': code, 'message': message},
                                 'request_id': request_id}, status_code=status,
                                 headers={'Retry-After': '60'} if status == 429 else None)
        await response(scope, receive, self.secure_send(send, request_id))


def create_app(settings: Settings | None = None, provider: Provider | None = None,
               http: httpx.AsyncClient | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app):
        log_path = configure_logging(settings)
        logger.info('service.started', extra={'fields': {
            'log_file': str(log_path), 'vision_model': settings.vision_model,
            'answer_model': settings.answer_model, 'response_format': settings.response_format,
            'vision_api': settings.vision_api, 'answer_api': settings.answer_api,
            'vision_reasoning_effort': settings.vision_reasoning_effort,
            'answer_reasoning_effort': settings.answer_reasoning_effort,
            'vision_max_output_tokens': settings.vision_max_output_tokens,
            'answer_max_output_tokens': settings.answer_max_output_tokens,
            'provider_connect_timeout_seconds': settings.provider_connect_timeout_seconds,
            'provider_connect_retries': settings.provider_connect_retries,
            'provider_retry_base_delay_seconds': settings.provider_retry_base_delay_seconds,
            'provider_timeout_seconds': settings.provider_timeout_seconds,
            'request_timeout_seconds': settings.request_timeout_seconds,
            'max_provider_calls': settings.max_provider_calls,
            'rate_limit_per_minute': settings.rate_limit_per_minute,
            'video_available': media_ready(settings), 'video_max_upload_mb': settings.video_max_upload_mb,
            'video_max_duration_seconds': settings.video_max_duration_seconds,
            'video_segment_seconds': settings.video_segment_seconds, 'video_sample_seconds': settings.video_sample_seconds,
            'video_parallelism': settings.video_parallelism,
            'asr_enabled': settings.asr_enabled, 'asr_service_url': settings.asr_service_url}})
        client = http or httpx.AsyncClient(follow_redirects=False, limits=httpx.Limits(
            max_connections=settings.max_concurrency * 3, max_keepalive_connections=10))
        try:
            upstream = provider or YandexProvider(settings, client)
            app.state.service = AnalysisService(settings, upstream)
            app.state.video_jobs = VideoJobs(settings, upstream, client)
            app.state.slots = asyncio.Semaphore(settings.max_concurrency)
            yield
            await app.state.video_jobs.close()
            tasks = list(app.state.service.inflight.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            app.state.service.cache.clear()
            logger.info('service.stopped')
        finally:
            if http is None:
                await client.aclose()

    app = FastAPI(title='ФотоПоиск', version='1.0.0', lifespan=lifespan,
                  description='Анализ фото через Yandex AI Studio. Фотографии людей не идентифицируются по лицу.')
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
        return JSONResponse({'status': 'ready' if configured else 'not_configured',
            'configured': configured, 'credentials_verified': False,
            'max_upload_mb': settings.max_upload_mb,
            'video_max_upload_mb': settings.video_max_upload_mb,
            'video_max_duration_seconds': settings.video_max_duration_seconds,
            'video_available': media_ready(settings),
            'transcription_enabled': settings.asr_enabled,
            'transcription_service': settings.asr_service_url if settings.asr_enabled else '',
            'request_timeout_seconds': settings.request_timeout_seconds,
            'max_provider_calls': settings.max_provider_calls,
            'message': 'Конфигурация заполнена; права проверяются при обращении к API.' if configured
                       else 'Задайте YANDEX_API_KEY (или IAM-токен) и YANDEX_FOLDER_ID в .env.'},
            status_code=200 if configured else 503)

    @app.get('/api/config')
    async def public_config():
        return {'max_upload_mb': settings.max_upload_mb, 'max_image_pixels': settings.max_image_pixels,
                'configured': settings.configured or provider is not None,
                'web_search': settings.enable_web_search, 'reverse_search': settings.enable_reverse_search,
                'ocr': settings.enable_ocr, 'transcription': settings.asr_enabled}

    @app.post('/api/analyze', response_model=AnalysisResult, openapi_extra={
        'requestBody': {'required': True, 'content': {'multipart/form-data': {'schema': {
            'type': 'object', 'required': ['image'], 'properties': {
                'image': {'type': 'string', 'format': 'binary'},
                'question': {'type': 'string', 'maxLength': 2000},
                'named_person': {'type': 'string', 'maxLength': 150},
                'history': {'type': 'string', 'description': 'JSON array of up to 6 role/content turns'},
                'search': {'type': 'string', 'enum': ['auto', 'on', 'off'], 'default': 'auto'},
                'ocr': {'type': 'string', 'enum': ['auto', 'on', 'off'], 'default': 'auto'},
                'refresh': {'type': 'boolean', 'default': False}}}}}}})
    async def analyze(request: Request):
        if not (settings.configured or provider is not None):
            raise ProviderError('not_configured',
                                'Сервис не настроен: нужны API-ключ Яндекса и идентификатор каталога.', 503)
        try:
            await asyncio.wait_for(app.state.slots.acquire(), settings.max_queue_wait_seconds)
        except TimeoutError:
            return error_response(request, 503, 'busy', 'Все обработчики заняты. Повторите запрос позже.')
        form = None
        try:
            if not request.headers.get('content-type', '').lower().startswith('multipart/form-data'):
                raise HTTPException(415, 'Ожидается multipart/form-data с полем image.')
            parser = MultiPartParser(request.headers, request.stream(), max_files=1,
                                     max_fields=7, max_part_size=20000)
            parser.spool_max_size = settings.max_upload_mb * 1024 * 1024 + 65536
            form = await parser.parse()
            if len(form.multi_items()) != len(form):
                raise HTTPException(422, 'Повторяющиеся поля недопустимы.')
            if set(form) - {'image', 'question', 'named_person', 'history', 'search', 'ocr', 'refresh'}:
                raise HTTPException(422, 'Неизвестный параметр запроса.')
            image = form.get('image')
            if not isinstance(image, StarletteUploadFile):
                raise HTTPException(422, 'Загрузите изображение в поле image.')
            fields = {}
            for key, maximum, default in [('question', 2000, ''), ('named_person', 150, ''),
                                            ('history', 18000, '[]'), ('search', 4, 'auto'),
                                            ('ocr', 4, 'auto'), ('refresh', 5, 'false')]:
                value = form.get(key, default)
                if not isinstance(value, str) or len(value) > maximum:
                    raise HTTPException(422, f'Некорректное поле {key}.')
                fields[key] = value.strip()
            if fields['search'] not in ('auto', 'on', 'off') or fields['ocr'] not in ('auto', 'on', 'off'):
                raise HTTPException(422, 'search и ocr: auto, on или off.')
            if fields['refresh'] not in ('true', 'false'):
                raise HTTPException(422, 'refresh: true или false.')
            if any(ord(x) < 32 for x in fields['named_person']):
                raise HTTPException(422, 'Имя должно быть в одной строке.')
            try:
                history = TypeAdapter(list[HistoryTurn]).validate_json(fields['history'])
                if len(history) > 6:
                    raise ValueError()
            except (ValidationError, ValueError):
                raise HTTPException(422, 'history: JSON-массив, максимум 6 сообщений user/assistant.')
            data = await image.read(settings.max_upload_mb * 1024 * 1024 + 1)
            prepared = await asyncio.to_thread(prepare_image, data, image.content_type or '', settings)
            protect_text(fields['question'], fields['named_person'], *(turn.content for turn in history))
            logger.debug('image.prepared', extra={'fields': {
                'uploaded_bytes': len(data), 'prepared_bytes': len(prepared.data),
                'width': prepared.width, 'height': prepared.height, 'mime': prepared.mime,
                'search_mode': fields['search'], 'ocr_mode': fields['ocr'],
                'history_turns': len(history), 'named_person_supplied': bool(fields['named_person'])}})
            result = await app.state.service.analyze(prepared, fields['question'], fields['named_person'],
                history, fields['search'], fields['ocr'], fields['refresh'] == 'true', request.state.principal)
            result.request_id = request.state.request_id
            return result
        except MultiPartException:
            raise HTTPException(422, 'Некорректная multipart-загрузка или слишком много полей.')
        except InvalidImage as exc:
            raise HTTPException(422, str(exc))
        finally:
            if form is not None:
                await form.close()
            app.state.slots.release()

    register_video_routes(app, settings, settings.configured or provider is not None)

    app.mount('/static', StaticFiles(directory=ROOT / 'static'), name='static')

    @app.get('/video', include_in_schema=False)
    async def video_page():
        return FileResponse(ROOT / 'static/video.html')

    @app.get('/', include_in_schema=False)
    async def home():
        return FileResponse(ROOT / 'static/index.html')

    return app


app = create_app()
