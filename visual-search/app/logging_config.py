"""Rotating JSON file logs; no request payloads, photographs or credentials."""
import json
import logging
import re
import traceback
from contextvars import ContextVar
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import ROOT, Settings

request_id_context = ContextVar('visual_search_request_id', default='-')
sensitive_text_context = ContextVar('visual_search_sensitive_text', default=())
logger = logging.getLogger('visual_search')
logger.addHandler(logging.NullHandler())
logger.propagate = False

PRIVATE_KEYS = {
    'authorization', 'apikey', 'yandexapikey', 'yandexiamtoken', 'token', 'accesstoken',
    'password', 'secret', 'headers', 'input', 'inputvalue', 'inputtext', 'output',
    'image', 'imageurl', 'imagedata', 'content', 'messages', 'prompt', 'instructions',
    'payload', 'requestbody', 'body', 'recognizedtext', 'ocrtext', 'fulltext', 'text',
}


def protect_text(*values):
    previous = sensitive_text_context.get()
    extra = tuple(v for v in values if isinstance(v, str) and len(v) >= 4)
    sensitive_text_context.set(tuple(dict.fromkeys(previous + extra))[-100:])


class SafeJSONFormatter(logging.Formatter):
    def __init__(self, secrets=()):
        super().__init__()
        self.secrets = set(s for s in secrets if s)

    def redact(self, value):
        for secret in sorted(self.secrets.union(sensitive_text_context.get()), key=len, reverse=True):
            value = value.replace(secret, '[REDACTED]')
        value = re.sub(r'data:image/[^\s;]+;base64,[A-Za-z0-9+/=\s]+', '[IMAGE_REDACTED]', value, flags=re.I)
        value = re.sub(r'(?i)\b(?:Bearer|Api-Key)\s+[^\s\"\',;]+', '[AUTH_REDACTED]', value)
        value = re.sub(r'(?i)https?://[^\s/@]+:[^\s/@]+@', 'https://[AUTH_REDACTED]@', value)
        value = re.sub(r'(?i)(\b(?:api[_-]?key|access[_-]?token|password|secret)\s*[:=]\s*)[^\s&\"\',;]+',
                       r'\1[REDACTED]', value)
        # Validation errors often echo an entire request under input_value.
        value = re.sub(r'(?is)\binput_value\s*=.*', 'input_value=[REDACTED]', value)
        return value

    def clean(self, value, depth=0):
        if depth > 7:
            return '[TRUNCATED]'
        if isinstance(value, dict):
            result = {}
            for k, v in list(value.items())[:40]:
                key = str(k)
                normalized = re.sub(r'[^a-z0-9]', '', key.casefold())
                result[self.redact(key)] = '[REDACTED]' if normalized in PRIVATE_KEYS else self.clean(v, depth+1)
            return result
        if isinstance(value, (list, tuple)):
            return [self.clean(v, depth+1) for v in value[:30]]
        if isinstance(value, str):
            cleaned = self.redact(value)
            return cleaned if len(cleaned) <= 12000 else cleaned[:12000] + ' [TRUNCATED]'
        if isinstance(value, (int, float, bool)) or value is None:
            return value
        return '[UNSUPPORTED_VALUE]'

    def format(self, record):
        entry = {
            'time': datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec='milliseconds'),
            'level': record.levelname, 'logger': record.name,
            'request_id': request_id_context.get(), 'event': record.getMessage(),
            **getattr(record, 'fields', {}),
        }
        if record.exc_info:
            entry['traceback'] = ''.join(traceback.format_exception(*record.exc_info))
        return json.dumps(self.clean(entry), ensure_ascii=False)


def configure_logging(settings: Settings) -> Path:
    path = settings.log_file
    if not path.is_absolute():
        path = ROOT / path
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    secrets = [getattr(settings, name).get_secret_value() for name in (
        'yandex_api_key', 'yandex_iam_token', 'yandex_search_api_key', 'yandex_ocr_api_key', 'service_token')]
    logger.setLevel(settings.log_level)
    for handler in list(logger.handlers):
        if isinstance(handler, RotatingFileHandler) and Path(handler.baseFilename) == path:
            handler.maxBytes = settings.log_max_bytes
            handler.backupCount = settings.log_backup_count
            handler.formatter.secrets.update(s for s in secrets if s)
            return path
        logger.removeHandler(handler)
        handler.close()
    handler = RotatingFileHandler(path, maxBytes=settings.log_max_bytes,
                                  backupCount=settings.log_backup_count, encoding='utf-8')
    handler.setFormatter(SafeJSONFormatter(secrets))
    logger.addHandler(handler)
    return path


def provider_error_for_log(raw):
    """Only the provider error object; never model output or the original input."""
    if not isinstance(raw, dict):
        return {'body_format': 'non_json_or_non_object'}
    error = raw.get('error', raw)
    if not isinstance(error, dict):
        return {'body_format': 'unrecognized_error_shape'}
    return {key: error[key] for key in ('code', 'message', 'details', 'type', 'param') if key in error}
