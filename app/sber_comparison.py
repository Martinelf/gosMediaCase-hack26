"""GigaChat Vision calls for video checks."""
import asyncio
import time
import uuid

import httpx

from .config import Settings
from .images import PreparedImage
from .prompts import DESCRIBE_VIDEO

class SberVisionClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient):
        self.settings, self.client = settings, client
        self._access_token = ''
        self._token_deadline = 0.0
        self._token_lock = asyncio.Lock()

    async def token(self):
        if self._access_token and time.monotonic() < self._token_deadline:
            return self._access_token
        async with self._token_lock:
            if self._access_token and time.monotonic() < self._token_deadline:
                return self._access_token
            response = await self.client.post(
                'https://ngw.devices.sberbank.ru:9443/api/v2/oauth',
                headers={'Authorization': 'Basic ' + self.settings.sber_auth_key.get_secret_value(),
                         'RqUID': str(uuid.uuid4()), 'Accept': 'application/json'},
                data={'scope': self.settings.sber_scope},
                timeout=httpx.Timeout(self.settings.provider_timeout_seconds),
            )
            if response.is_error:
                raise RuntimeError(f'GigaChat authorization failed (HTTP {response.status_code})')
            data = response.json()
            access_token = data.get('access_token')
            if not isinstance(access_token, str) or not access_token:
                raise RuntimeError('GigaChat authorization returned no access token')
            self._access_token = access_token
            self._token_deadline = time.monotonic() + 1700
            return access_token

    async def upload_frames(self, frames: list[tuple[float, PreparedImage]]):
        token = await self.token()
        ids = []
        try:
            for index, (_, image) in enumerate(frames):
                response = await self.client.post(
                    'https://api.giga.chat/v1/files',
                    headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json'},
                    data={'purpose': 'general'},
                    files={'file': (f'frame-{index + 1}.jpg', image.data, image.mime)},
                    timeout=httpx.Timeout(self.settings.provider_timeout_seconds),
                )
                if response.is_error:
                    raise RuntimeError(f'GigaChat image upload failed (HTTP {response.status_code})')
                file_id = response.json().get('id')
                if not isinstance(file_id, str) or not file_id:
                    raise RuntimeError('GigaChat image upload returned no file id')
                ids.append(file_id)
        except Exception:
            await self.delete_files(ids)
            raise
        return ids

    async def delete_files(self, ids: list[str]):
        if not ids:
            return
        try:
            token = await self.token()
            for file_id in ids:
                await self.client.post(f'https://api.giga.chat/v1/files/{file_id}/delete',
                    headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json'},
                    timeout=httpx.Timeout(30))
        except Exception:
            # Deletion is best effort; generation results are retained locally.
            return

    async def describe(self, model: str, frames: list[tuple[float, PreparedImage]],
                       file_ids: list[str], start: float, end: float):
        token = await self.token()
        messages = [{'role': 'system', 'content': DESCRIBE_VIDEO}]
        for index, ((stamp, _), file_id) in enumerate(zip(frames, file_ids)):
            prefix = f'Интервал {start:.3f}–{end:.3f} секунд. Кадры по порядку.\n' if index == 0 else ''
            messages.append({'role': 'user', 'content': prefix + f'Кадр на отметке {stamp:.3f} секунд:',
                             'attachments': [file_id]})
        payload = {'model': model, 'messages': messages,
            'temperature': 0.1, 'max_tokens': 2048, 'stream': False}
        started = time.monotonic()
        response = await self.client.post('https://api.giga.chat/v1/chat/completions',
            headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json'}, json=payload,
            timeout=httpx.Timeout(self.settings.provider_timeout_seconds))
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if response.is_error:
            raise RuntimeError(f'GigaChat generation failed (HTTP {response.status_code})')
        data = response.json()
        choices = data.get('choices') or []
        if not choices or not isinstance(choices[0].get('message', {}).get('content'), str):
            raise RuntimeError('GigaChat returned no text answer')
        usage = data.get('usage') if isinstance(data.get('usage'), dict) else {}
        return {'response': choices[0]['message']['content'], 'duration_ms': elapsed_ms,
                'input_tokens': usage.get('prompt_tokens'),
                'output_tokens': usage.get('completion_tokens'),
                'status': 'success', 'error': ''}
