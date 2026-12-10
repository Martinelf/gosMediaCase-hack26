import hashlib
import hmac
import secrets
import time
import uuid
from collections import OrderedDict, deque
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from .config import Settings
from .logging_config import logger, request_id_context, sensitive_text_context

class RequestGate:
    """Authenticate and bound video requests before reading the upload."""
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
            known_paths = {'/api/config', '/health/live', '/health/ready', '/', '/docs', '/openapi.json'}
            route = path if path in known_paths else ('/api/videos/{job_id}' if path.startswith('/api/videos/') else '/api/model-comparisons' if path.startswith('/api/model-comparisons') else '/api/videos' if path == '/api/videos' else '/static/*' if path.startswith('/static/') else '[unmatched]')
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
            is_video = scope.get('method') == 'POST' and (scope['path'] in {'/api/videos', '/api/model-comparisons'} or (scope['path'].startswith(('/api/batches/', '/api/folder-checks/')) and scope['path'].endswith('/files')))
            limit = self.settings.video_max_upload_mb * 1024 * 1024 + 65536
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
