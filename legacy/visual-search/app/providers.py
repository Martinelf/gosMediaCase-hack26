import asyncio
import base64
import ipaddress
import json
import re
import time
from dataclasses import dataclass, field
from typing import Protocol, TypeVar
from urllib.parse import urlsplit

import httpx
from defusedxml import ElementTree
from pydantic import BaseModel, ValidationError

from .config import Settings
from .images import PreparedImage
from .generation_schema import GeneratedDraftAnswer, generation_model, strict_json_schema
from .logging_config import logger, provider_error_for_log
from .models import DraftAnswer, Observation, PersonMention, Source
from .prompts import DESCRIBE_VIDEO, EXTRACT_PERSON, OBSERVE, SYNTHESIZE
from .video_models import ClipDescription
from .usage import LifetimeUsage, generation_usage, usage_summary

T = TypeVar('T', bound=BaseModel)


class ProviderError(Exception):
    def __init__(self, code: str, message: str, status: int = 502, details: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status
        self.details = details or {}
        # Never put generated content in error details or logs.
        self.raw_response = ''


@dataclass
class CallBudget:
    maximum: int
    used: int = 0
    calls: list[dict] = field(default_factory=list, repr=False)

    def consume(self):
        if self.used >= self.maximum:
            raise ProviderError('call_budget_exceeded', 'Достигнут лимит обращений к внешним API.')
        self.used += 1

    def summary(self):
        return {'provider_calls': self.used, **usage_summary(self.calls)}


class Provider(Protocol):
    async def observe(self, image: PreparedImage, budget: CallBudget) -> Observation: ...
    async def synthesize(self, data: dict, budget: CallBudget) -> DraftAnswer: ...
    async def extract_person(self, text: str, budget: CallBudget) -> PersonMention: ...
    async def describe_video(self, frames: list[tuple[float, PreparedImage]], start: float, end: float, budget: CallBudget) -> ClipDescription: ...
    async def ocr(self, image: PreparedImage, budget: CallBudget) -> str: ...
    async def web_search(self, query: str, budget: CallBudget) -> list[Source]: ...
    async def reverse_search(self, image: PreparedImage, budget: CallBudget) -> list[Source]: ...


def safe_url(value: str) -> str | None:
    value = value.strip()
    try:
        p = urlsplit(value)
        if p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password:
            return None
        if p.hostname.lower() == 'localhost' or p.hostname.lower().endswith(('.local', '.internal')):
            return None
        try:
            if not ipaddress.ip_address(p.hostname).is_global:
                return None
        except ValueError:
            pass
        if len(value) > 2048 or any(ord(c) < 33 for c in value):
            return None
        return value
    except ValueError:
        return None


def plain_text(text: str) -> str:
    return re.sub(r'<[^>]*>', '', text).strip()


def parse_model_json(text: str, schema: type[T]) -> T:
    text = text.strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text)
    try:
        value = json.loads(text)
        if isinstance(value, dict) and len(value) == 1:
            wrapper = next(iter(value))
            nested = value[wrapper]
            required = {name for name, field in schema.model_fields.items() if field.is_required()}
            if wrapper in ('result', 'data', 'observation', 'answer') and isinstance(nested, dict) and required <= nested.keys():
                logger.debug('provider.json_unwrapped', extra={'fields': {'wrapper': wrapper}})
                value = nested
        return schema.model_validate(value)
    except (ValidationError, ValueError) as exc:
        # Record validation types/known field paths without values or raw Pydantic messages.
        issues = []
        if isinstance(exc, ValidationError):
            allowed = set(schema.model_fields)
            for definition in schema.model_json_schema().get('$defs', {}).values():
                allowed.update(definition.get('properties', {}))
            for issue in exc.errors(include_input=False, include_context=False, include_url=False)[:20]:
                path = [str(x) if type(x) is int or x in allowed else '[field]' for x in issue['loc']]
                issues.append({'field': '.'.join(path) or '[root]', 'type': issue['type']})
        details = {'validation_issues': issues}
        logger.warning('provider.schema_validation_failed', extra={'fields': details})
        raise ProviderError('invalid_model_output', 'Модель вернула ответ, не соответствующий JSON-схеме.',
                            details=details) from exc


def response_diagnostics(raw: dict, stage: str, max_output_tokens: int) -> dict:
    """Only enumerated metadata and numeric usage; no image text, reasoning or raw errors."""
    details = {'stage': stage, 'max_output_tokens': max_output_tokens}
    statuses = {'completed', 'incomplete', 'failed', 'queued', 'in_progress', 'cancelled'}
    status = raw.get('status')
    details['response_status'] = status if isinstance(status, str) and status in statuses else 'unknown'
    incomplete = raw.get('incomplete_details')
    if isinstance(incomplete, dict):
        reason = incomplete.get('reason')
        details['incomplete_reason'] = reason if reason in ('max_output_tokens', 'content_filter') else 'other'
    error = raw.get('error')
    if isinstance(error, dict):
        code = error.get('code')
        allowed = {'server_error', 'rate_limit_exceeded', 'model_call_error',
                   'context_length_exceeded', 'invalid_request_error', 'content_filter',
                   'permission_denied', 'unauthorized', 'invalid_prompt'}
        details['provider_error_code'] = code if isinstance(code, str) and code in allowed else 'other'
    usage = raw.get('usage')
    if isinstance(usage, dict):
        values = {k: usage.get(k) for k in ('input_tokens', 'output_tokens', 'total_tokens')}
        output_details = usage.get('output_tokens_details')
        if isinstance(output_details, dict):
            values['reasoning_tokens'] = output_details.get('reasoning_tokens')
        details['usage'] = {k: v for k, v in values.items() if type(v) is int and v >= 0}
    return details


def response_output_text(raw: dict) -> str:
    """User-facing messages only; never reasoning, tool inputs or API metadata."""
    output = raw.get('output')
    if not isinstance(output, list):
        return ''
    texts = []
    for item in output:
        if not isinstance(item, dict) or item.get('type') != 'message' or item.get('phase') == 'commentary':
            continue
        content = item.get('content')
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            value = part.get('text') if part.get('type') == 'output_text' else (
                part.get('refusal') if part.get('type') == 'refusal' else None)
            if isinstance(value, str) and value:
                texts.append(value)
    return '\n'.join(texts)


def completed_response_json(raw: dict, schema: type[T], stage: str, max_output_tokens: int) -> T:
    details = response_diagnostics(raw, stage, max_output_tokens)
    status = details['response_status']
    reason = details.get('incomplete_reason')
    if status == 'incomplete':
        if reason == 'max_output_tokens':
            raise ProviderError('model_output_limit',
                f'Модель исчерпала лимит {max_output_tokens} выходных токенов до завершения ответа. '
                'Проверьте настройки рассуждений и лимит токенов для этого этапа.', details=details)
        if reason == 'content_filter':
            raise ProviderError('model_content_filter', 'Модель остановила ответ по правилам обработки содержимого.',
                                422, details=details)
        raise ProviderError('incomplete_model_output', 'Модель вернула незавершённый ответ. Причина не указана.',
                            details=details)
    if status == 'failed':
        code = details.get('provider_error_code')
        if code == 'rate_limit_exceeded':
            raise ProviderError('provider_rate_limit', 'Яндекс сообщил о превышении квоты или числа запросов.',
                                503, details=details)
        if code == 'context_length_exceeded':
            raise ProviderError('model_context_limit', 'Входные данные превысили допустимый контекст модели.',
                                422, details=details)
        if code in ('permission_denied', 'unauthorized'):
            raise ProviderError('provider_access_denied', 'Модель отклонила доступ. Проверьте роли и каталог.',
                                503, details=details)
        if code in ('invalid_prompt', 'invalid_request_error'):
            raise ProviderError('provider_configuration',
                'Яндекс отклонил инструкцию или JSON-схему запроса. Подробная причина записана в лог.',
                503, details=details)
        raise ProviderError('model_generation_failed',
            'Яндекс сообщил об ошибке генерации. Код причины доступен в error.details.provider_error_code.',
            503, details=details)
    if status in ('queued', 'in_progress', 'cancelled'):
        raise ProviderError('model_not_completed', 'Яндекс не вернул завершённый синхронный ответ.', details=details)
    if status != 'completed':
        raise ProviderError('invalid_provider_response', 'Ответ Яндекса не содержит корректного статуса генерации.',
                            details=details)
    try:
        messages = [item for item in raw.get('output', [])
                    if isinstance(item, dict) and item.get('type') == 'message'
                    and item.get('phase') != 'commentary']
        if not messages:
            raise ValueError('no final message')
        message = messages[-1]
        if message.get('status') not in ('completed', None):
            raise ValueError('unfinished message')
        parts = message.get('content', [])
        if not isinstance(parts, list):
            raise ValueError('invalid content')
        if any(isinstance(part, dict) and part.get('type') == 'refusal' for part in parts):
            raise ProviderError('model_refusal', 'Модель отказалась обрабатывать этот запрос.', 422, details=details)
        output = '\n'.join(part['text'] for part in parts
                           if isinstance(part, dict) and part.get('type') == 'output_text')
        return parse_model_json(output, schema)
    except ProviderError as exc:
        exc.details = {**details, **exc.details}
        raise
    except (TypeError, KeyError, ValueError) as exc:
        raise ProviderError('invalid_model_output', 'Модель не вернула завершённый текстовый JSON-ответ.',
                            details=details) from exc


class YandexProvider:
    def __init__(self, settings: Settings, client: httpx.AsyncClient):
        self.settings, self.client = settings, client
        self.lifetime_usage = LifetimeUsage()

    def headers(self, service: str = 'model') -> dict[str, str]:
        s = self.settings
        specific = {'search': s.yandex_search_api_key, 'ocr': s.yandex_ocr_api_key}.get(service)
        key = specific.get_secret_value() if specific else ''
        key = key or s.yandex_api_key.get_secret_value()
        auth = f'Api-Key {key}' if key else f'Bearer {s.yandex_iam_token.get_secret_value()}'
        return {'Authorization': auth, 'x-folder-id': s.yandex_folder_id,
                'OpenAI-Project': s.yandex_folder_id, 'x-project': s.yandex_folder_id,
                'x-data-logging-enabled': 'false'}

    async def post(self, url: str, payload: dict, budget: CallBudget, service='model', operation=None) -> dict:
        operation = operation or ('ocr' if service == 'ocr' else
                    ('reverse_image_search' if url.endswith('/search_by_image') else
                    ('web_search' if service == 'search' else 'generation')))
        maximum = self.settings.provider_connect_retries + 1
        for attempt in range(1, maximum + 1):
            try:
                return await self._post_once(url, payload, budget, service, operation, attempt)
            except ProviderError as exc:
                # Retry only failures before establishing a connection. Reading/writing an
                # already submitted generation is ambiguous and may duplicate paid work.
                if (not isinstance(exc.__cause__, (httpx.ConnectError, httpx.ConnectTimeout))
                        or exc.details.get('http_status') is not None):
                    raise
                exc.details = {**exc.details, 'attempts': attempt, 'max_attempts': maximum}
                if attempt == maximum or budget.used >= budget.maximum:
                    exc.details['retry_stop_reason'] = 'attempt_limit' if attempt == maximum else 'call_budget'
                    logger.warning('provider.retries_exhausted', extra={'fields': {
                        **exc.details, 'provider_service': service, 'operation': operation,
                        'error_code': exc.code}})
                    raise
                delay = min(self.settings.provider_retry_base_delay_seconds * 2 ** (attempt - 1), 30)
                logger.warning('provider.retry_scheduled', extra={'fields': {
                    'provider_service': service, 'operation': operation, 'failed_attempt': attempt,
                    'next_attempt': attempt + 1, 'max_attempts': maximum, 'delay_seconds': delay,
                    'error_code': exc.code, 'exception_type': type(exc.__cause__).__name__,
                    'provider_calls': budget.used}})
                await self._wait_before_retry(delay)

    async def _wait_before_retry(self, delay: float):
        await asyncio.sleep(delay)

    async def _post_once(self, url: str, payload: dict, budget: CallBudget,
                         service, operation, attempt) -> dict:
        budget.consume()
        started = time.monotonic()
        call = {'operation': operation, 'outcome': 'error', 'usage': {}, 'http_status': None,
                'call_number': budget.used, 'attempt': attempt}
        budget.calls.append(call)
        timeout = httpx.Timeout(self.settings.provider_timeout_seconds,
                                connect=self.settings.provider_connect_timeout_seconds,
                                pool=self.settings.provider_connect_timeout_seconds)
        logger.debug('provider.request_started', extra={'fields': {
            'provider_service': service, 'call_number': budget.used,
            'attempt': attempt,
            'api_kind': 'chat_completions' if url.endswith('/chat/completions') else
                        ('responses' if url.endswith('/responses') else service),
            'model': payload.get('model') if service == 'model' else None,
            'max_output_tokens': payload.get('max_output_tokens', payload.get('max_tokens')),
            'reasoning_effort': payload.get('reasoning', {}).get('effort', payload.get('reasoning_effort')),
            'response_format': payload.get('text', {}).get('format', {}).get('type',
                              payload.get('response_format', {}).get('type')),
            'timeout_seconds': self.settings.provider_timeout_seconds,
            'connect_timeout_seconds': self.settings.provider_connect_timeout_seconds,
            'operation': operation}})
        try:
            async with self.client.stream('POST', url, json=payload, headers=self.headers(service),
                                          timeout=timeout) as response:
                call['http_status'] = response.status_code
                if response.status_code != 200:
                    call['outcome'] = 'http_error'
                    status = response.status_code
                    # Parse a bounded error envelope; never log the submitted payload or raw HTML.
                    error_data = bytearray()
                    async for chunk in response.aiter_bytes():
                        error_data.extend(chunk[:max(0, 65536-len(error_data))])
                        if len(error_data) >= 65536:
                            break
                    try:
                        error_body = json.loads(error_data)
                    except (ValueError, TypeError):
                        error_body = None
                    logger.error('provider.http_error', extra={'fields': {
                        'provider_service': service, 'http_status': status,
                        'duration_ms': int((time.monotonic()-started)*1000),
                        'provider_error': provider_error_for_log(error_body)}})
                    if status in (401, 403):
                        if service == 'ocr':
                            raise ProviderError('provider_access_denied',
                                'Нет доступа к Yandex Vision OCR: проверьте роль ai.vision.user '
                                'и область действия API-ключа.', 503)
                        raise ProviderError('provider_access_denied',
                            'Яндекс отклонил доступ: проверьте API-ключ, каталог и роли.', 503)
                    if status == 429:
                        raise ProviderError('provider_rate_limit', 'Исчерпана квота или частота запросов Яндекса.', 503)
                    if status in (400, 404, 422):
                        raise ProviderError('provider_configuration',
                            'Яндекс отклонил параметры. Проверьте модель, каталог, RESPONSE_FORMAT '
                            'и настройки *_REASONING_EFFORT.', 503)
                    raise ProviderError('provider_unavailable', 'Внешний сервис Яндекса временно недоступен.', 503)
                chunks, size = [], 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > self.settings.max_provider_response_mb * 1024 * 1024:
                        raise ProviderError('provider_response_too_large', 'Слишком большой ответ внешнего API.')
                    chunks.append(chunk)
                value = json.loads(b''.join(chunks))
                if not isinstance(value, dict):
                    raise ValueError('not an object')
                call['usage'] = generation_usage(value)
                call['outcome'] = 'completed'
                if isinstance(value.get('error'), dict) or value.get('status') == 'failed':
                    call['outcome'] = 'provider_failed'
                elif value.get('status') in ('incomplete', 'queued', 'in_progress', 'cancelled'):
                    call['outcome'] = 'incomplete'
                elif isinstance(value.get('choices'), list) and value['choices']:
                    first = value['choices'][0]
                    if isinstance(first, dict) and first.get('finish_reason') != 'stop':
                        call['outcome'] = 'incomplete'
                logger.debug('provider.http_completed', extra={'fields': {
                    'provider_service': service, 'http_status': response.status_code,
                    'response_bytes': size, 'duration_ms': int((time.monotonic()-started)*1000)}})
                return value
        except ProviderError:
            raise
        except httpx.TimeoutException as exc:
            call['outcome'] = 'timeout'
            phase = ('connect' if isinstance(exc, httpx.ConnectTimeout) else
                     'read' if isinstance(exc, httpx.ReadTimeout) else
                     'write' if isinstance(exc, httpx.WriteTimeout) else
                     'pool' if isinstance(exc, httpx.PoolTimeout) else 'unknown')
            details = {'timeout_phase': phase, 'exception_type': type(exc).__name__,
                       'http_status': call['http_status'],
                       'operation': operation, 'elapsed_ms': int((time.monotonic()-started)*1000),
                       'connect_timeout_seconds': self.settings.provider_connect_timeout_seconds,
                       'read_timeout_seconds': self.settings.provider_timeout_seconds}
            logger.exception('provider.timeout', extra={'fields': details})
            message = ('Не удалось установить соединение или TLS с Яндексом за отведённое время.'
                       if phase == 'connect' else 'Превышено время ожидания данных от Яндекса.')
            raise ProviderError('provider_timeout', message, 504, details=details) from exc
        except httpx.HTTPError as exc:
            call['outcome'] = 'connection_error'
            details = {'exception_type': type(exc).__name__, 'operation': operation,
                       'http_status': call['http_status'], 'elapsed_ms': int((time.monotonic()-started)*1000)}
            logger.exception('provider.connection_error', extra={'fields': {'provider_service': service, **details}})
            raise ProviderError('provider_connection', 'Не удалось соединиться с API Яндекса.', 503,
                                details=details) from exc
        except (ValueError, KeyError, TypeError) as exc:
            call['outcome'] = 'invalid_response'
            logger.warning('provider.invalid_response', extra={'fields': {
                'provider_service': service, 'exception_type': type(exc).__name__}})
            raise ProviderError('invalid_provider_response', 'Получен некорректный ответ внешнего API.') from exc
        except asyncio.CancelledError:
            call['outcome'] = 'cancelled'
            raise
        finally:
            call['duration_ms'] = int((time.monotonic()-started)*1000)
            lifetime = self.lifetime_usage.record(call)
            logger.info('yandex.api_usage', extra={'fields': {
                **call, 'provider_service': service,
                'model': payload.get('model') if service == 'model' else None,
                'usage_reported': bool(call['usage']), 'lifetime': lifetime}})

    async def response(self, model: str, instructions: str, content: list[dict],
                       schema: type[T], budget: CallBudget, *, stage: str,
                       max_output_tokens: int, reasoning_effort: str, api: str = 'responses') -> T:
        s = self.settings
        uri = model if model.startswith('gpt://') else f'gpt://{s.yandex_folder_id}/{model}'
        output_model = generation_model(schema) if s.response_format == 'json_schema' else schema
        output_schema = strict_json_schema(output_model) if s.response_format == 'json_schema' else schema.model_json_schema()
        if api == 'chat_completions':
            return await self.chat_response(uri, instructions, content, output_model, output_schema,
                                            budget, stage, max_output_tokens, reasoning_effort)
        payload = {'model': uri, 'store': False, 'background': False, 'max_output_tokens': max_output_tokens,
                   'instructions': instructions + '\nJSON schema:\n' + json.dumps(output_schema, ensure_ascii=False),
                   'input': [{'role': 'user', 'content': content}]}
        if reasoning_effort != 'default':
            payload['reasoning'] = {'effort': reasoning_effort}
        if s.response_format == 'json_schema':
            payload['text'] = {'format': {'type': 'json_schema', 'name': schema.__name__,
                                          'schema': output_schema, 'strict': True}}
        elif s.response_format == 'json_object':
            payload['text'] = {'format': {'type': 'json_object'}}
        raw = await self.post(s.yandex_ai_endpoint.rstrip('/') + '/v1/responses', payload, budget, operation=stage)
        diagnostics = response_diagnostics(raw, stage, max_output_tokens)
        logger.debug('provider.generation_result', extra={'fields': diagnostics})
        try:
            result = completed_response_json(raw, output_model, stage, max_output_tokens)
            result = result.to_public() if isinstance(result, GeneratedDraftAnswer) else result
            result._raw_response = response_output_text(raw)
            return result
        except ProviderError as exc:
            exc.raw_response = response_output_text(raw)
            logger.error('provider.generation_error', extra={'fields': {
                **diagnostics, 'error_code': exc.code,
                'provider_error': provider_error_for_log(raw)}})
            raise

    async def chat_response(self, uri, instructions, content, output_model, output_schema,
                            budget, stage, max_output_tokens, reasoning_effort):
        converted = []
        for item in content:
            if item['type'] == 'input_text':
                converted.append({'type': 'text', 'text': item['text']})
            elif item['type'] == 'input_image':
                converted.append({'type': 'image_url', 'image_url': {
                    'url': item['image_url'], 'detail': item.get('detail', 'auto')}})
        # A concrete output shape avoids confusing a JSON schema with the requested object.
        if stage == 'vision':
            example = {'title': '', 'category': 'other', 'description': '', 'visible_features': [],
                       'visible_text': '', 'contains_people': True, 'confidence': 'low',
                       'confidence_reason': '', 'alternatives': [], 'search_query': '', 'needs_search': False}
        elif stage == 'video_segment':
            example = {'description': ''}
        elif stage == 'identity_context':
            example = {'name': '', 'quote': '', 'relation': 'unclear', 'ambiguous': True}
        else:
            example = {'title': '', 'category': '', 'short_description': '', 'description': '',
                       'attributes': [] if output_model is GeneratedDraftAnswer else {},
                       'confidence': 'low', 'confidence_reason': '', 'alternatives': [],
                       'facts': [], 'source_ids': [], 'related_questions': []}
        guide = ('\nВерни один JSON-объект с данными, а не определение схемы. '
                 'Не используй обёртки result/data/Observation. Заполни фактическими значениями '
                 'эту форму; пустые строки ниже обозначают места для твоего ответа:\n' +
                 json.dumps(example, ensure_ascii=False))
        if stage == 'vision':
            guide += '\nДопустимые category: ' + ', '.join(Observation.model_json_schema()['properties']['category']['enum'])
        payload = {'model': uri, 'messages': [
            {'role': 'system', 'content': instructions + guide},
            {'role': 'user', 'content': converted}],
            'max_tokens': max_output_tokens, 'temperature': 0.1, 'stream': False}
        if reasoning_effort != 'default':
            payload['reasoning_effort'] = reasoning_effort
        if self.settings.response_format == 'json_object':
            payload['response_format'] = {'type': 'json_object'}
        elif self.settings.response_format == 'json_schema':
            payload['response_format'] = {'type': 'json_schema', 'json_schema': {
                'name': output_model.__name__, 'schema': output_schema, 'strict': True}}
        raw = await self.post(self.settings.yandex_ai_endpoint.rstrip('/') + '/v1/chat/completions', payload, budget, operation=stage)
        diagnostics = {'stage': stage, 'api': 'chat_completions', 'max_output_tokens': max_output_tokens}
        try:
            if isinstance(raw.get('error'), dict):
                normalized = {'status': 'failed', 'error': raw['error']}
            else:
                choice = raw['choices'][0]
                finish = choice.get('finish_reason')
                diagnostics['finish_reason'] = finish if finish in ('stop', 'length', 'content_filter', 'tool_calls') else 'other'
                usage = raw.get('usage') if isinstance(raw.get('usage'), dict) else {}
                normalized = {'status': 'completed', 'usage': {
                    'input_tokens': usage.get('prompt_tokens'), 'output_tokens': usage.get('completion_tokens'),
                    'total_tokens': usage.get('total_tokens'),
                    'output_tokens_details': usage.get('completion_tokens_details')},
                    'output': [{'type': 'message', 'content': [
                        {'type': 'refusal', 'refusal': choice['message']['refusal']} if choice.get('message', {}).get('refusal') else
                        {'type': 'output_text', 'text': choice['message']['content']}]}]}
                if finish in ('length', 'content_filter'):
                    normalized['status'] = 'incomplete'
                    normalized['incomplete_details'] = {'reason': 'max_output_tokens' if finish == 'length' else 'content_filter'}
                elif finish != 'stop':
                    normalized['status'] = 'in_progress'
            diagnostics.update(response_diagnostics(normalized, stage, max_output_tokens))
            logger.debug('provider.generation_result', extra={'fields': diagnostics})
            result = completed_response_json(normalized, output_model, stage, max_output_tokens)
            result = result.to_public() if isinstance(result, GeneratedDraftAnswer) else result
            result._raw_response = response_output_text(normalized)
            return result
        except ProviderError as exc:
            exc.raw_response = response_output_text(normalized)
            exc.details = {**diagnostics, **exc.details}
            logger.error('provider.generation_error', extra={'fields': {
                **diagnostics, 'error_code': exc.code, 'provider_error': provider_error_for_log(raw)}})
            raise
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ProviderError('invalid_provider_response', 'Яндекс вернул некорректный ответ Chat Completions.',
                                details=diagnostics) from exc

    async def observe(self, image: PreparedImage, budget: CallBudget) -> Observation:
        return await self.response(self.settings.vision_model, OBSERVE,
            [{'type': 'input_text', 'text': 'Опиши изображение и верни JSON.'},
             {'type': 'input_image', 'image_url': 'data:' + image.mime + ';base64,' +
              base64.b64encode(image.data).decode(), 'detail': 'auto'}], Observation, budget,
              stage='vision', max_output_tokens=self.settings.vision_max_output_tokens,
              reasoning_effort=self.settings.vision_reasoning_effort, api=self.settings.vision_api)

    async def synthesize(self, data: dict, budget: CallBudget) -> DraftAnswer:
        # No image is sent to the answering model: person biographies cannot be based on a face.
        return await self.response(self.settings.answer_model, SYNTHESIZE,
            [{'type': 'input_text', 'text': json.dumps(data, ensure_ascii=False)}], DraftAnswer, budget,
            stage='synthesis', max_output_tokens=self.settings.answer_max_output_tokens,
            reasoning_effort=self.settings.answer_reasoning_effort, api=self.settings.answer_api)

    async def describe_video(self, frames: list[tuple[float, PreparedImage]], start: float,
                             end: float, budget: CallBudget) -> ClipDescription:
        content = [{'type': 'input_text', 'text': f'Интервал {start:.3f}–{end:.3f} секунд. Кадры по порядку:'}]
        for timestamp, image in frames:
            content.extend([{'type': 'input_text', 'text': f'Кадр на отметке {timestamp:.3f} секунд:'},
                {'type': 'input_image', 'image_url': 'data:' + image.mime + ';base64,' +
                    base64.b64encode(image.data).decode(), 'detail': 'auto'}])
        return await self.response(self.settings.vision_model, DESCRIBE_VIDEO, content, ClipDescription, budget,
            stage='video_segment', max_output_tokens=self.settings.vision_max_output_tokens,
            reasoning_effort=self.settings.vision_reasoning_effort, api=self.settings.vision_api)

    async def extract_person(self, text: str, budget: CallBudget) -> PersonMention:
        return await self.response(self.settings.answer_model, EXTRACT_PERSON,
            [{'type': 'input_text', 'text': json.dumps({'recognized_text': text}, ensure_ascii=False)}],
            PersonMention, budget, stage='identity_context',
            max_output_tokens=self.settings.answer_max_output_tokens,
            reasoning_effort=self.settings.answer_reasoning_effort, api=self.settings.answer_api)

    async def ocr(self, image: PreparedImage, budget: CallBudget) -> str:
        raw = await self.post(self.settings.yandex_ai_endpoint.rstrip('/') + '/ocr/v1/recognizeText',
            {'mimeType': 'JPEG', 'languageCodes': ['*'], 'model': 'page',
             'content': base64.b64encode(image.data).decode()}, budget, 'ocr')
        return str(raw.get('textAnnotation', {}).get('fullText', ''))[:12000]

    async def web_search(self, query: str, budget: CallBudget) -> list[Source]:
        raw = await self.post(self.settings.yandex_search_endpoint.rstrip('/') + '/v2/web/search',
            {'folderId': self.settings.yandex_folder_id,
             'query': {'searchType': 'SEARCH_TYPE_RU', 'queryText': query[:400],
                       'familyMode': 'FAMILY_MODE_MODERATE'},
             'groupSpec': {'groupMode': 'GROUP_MODE_DEEP', 'groupsOnPage': '5', 'docsInGroup': '1'},
             'maxPassages': '3', 'responseFormat': 'FORMAT_XML'}, budget, 'search')
        try:
            root = ElementTree.fromstring(base64.b64decode(raw['rawData'], validate=True))
            result = []
            error = root.find('.//error')
            if error is not None:
                raise ProviderError('search_error', 'Поисковый API не смог выполнить запрос.')
            for doc in root.findall('.//doc')[:8]:
                url = safe_url(doc.findtext('url', ''))
                if url:
                    title = ''.join(doc.find('title').itertext()) if doc.find('title') is not None else url
                    snippets = [''.join(p.itertext()) for p in doc.findall('.//passage')]
                    result.append(Source(id='', title=title[:350], url=url, kind='web',
                                         snippet=' '.join(snippets)[:1800]))
            return result
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError('invalid_search_response', 'Не удалось прочитать результаты поиска.') from exc

    async def reverse_search(self, image: PreparedImage, budget: CallBudget) -> list[Source]:
        raw = await self.post(self.settings.yandex_search_endpoint.rstrip('/') + '/v2/image/search_by_image',
            {'folderId': self.settings.yandex_folder_id, 'data': base64.b64encode(image.data).decode(),
             'page': '0', 'familyMode': 'FAMILY_MODE_MODERATE'}, budget, 'search')
        try:
            return [Source(id='', title=plain_text(x.get('pageTitle', ''))[:350] or url,
                           url=url, kind='reverse_image', snippet=plain_text(x.get('passage', ''))[:1800])
                    for x in raw.get('images', [])[:8] if (url := safe_url(x.get('pageUrl', '')))]
        except (TypeError, AttributeError) as exc:
            raise ProviderError('invalid_search_response', 'Не удалось прочитать результаты поиска изображений.') from exc
