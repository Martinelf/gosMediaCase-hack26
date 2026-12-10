"""GigaChat Vision comparison calls and a local, persistent result table."""
import asyncio
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

from .config import ROOT, Settings
from .images import PreparedImage
from .prompts import DESCRIBE_VIDEO

MODELS = [
    ('GigaChat-3-Ultra', 'GigaChat Ultra', False),
    ('GigaChat-2-Max', 'GigaChat Max', True),
    ('GigaChat-2-Pro', 'GigaChat Pro', True),
    ('GigaChat-2', 'GigaChat Lite', False),
]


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


class ComparisonStore:
    def __init__(self, path: Path | None = None):
        self.path = path or ROOT / 'runtime' / 'model-comparisons.sqlite3'

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute('''CREATE TABLE IF NOT EXISTS model_comparison_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT, comparison_id TEXT NOT NULL,
            owner TEXT NOT NULL, created_at TEXT NOT NULL, video_name TEXT NOT NULL,
            interval_index INTEGER NOT NULL, start_seconds REAL NOT NULL, end_seconds REAL NOT NULL,
            frame_times TEXT NOT NULL, model_id TEXT NOT NULL, model_name TEXT NOT NULL,
            status TEXT NOT NULL, duration_ms INTEGER, input_tokens INTEGER, output_tokens INTEGER,
            response TEXT NOT NULL, error TEXT NOT NULL)''')
        connection.execute('CREATE INDEX IF NOT EXISTS idx_comparison_owner ON model_comparison_results(owner, id DESC)')
        return connection

    def save(self, owner: str, video_name: str, rows: list[dict]):
        with self._connect() as db:
            db.executemany('''INSERT INTO model_comparison_results
                (comparison_id, owner, created_at, video_name, interval_index, start_seconds,
                 end_seconds, frame_times, model_id, model_name, status, duration_ms,
                 input_tokens, output_tokens, response, error)
                VALUES (:comparison_id, :owner, :created_at, :video_name, :interval_index,
                 :start_seconds, :end_seconds, :frame_times, :model_id, :model_name, :status,
                 :duration_ms, :input_tokens, :output_tokens, :response, :error)''', rows)

    def latest(self, owner: str):
        with self._connect() as db:
            latest = db.execute('SELECT comparison_id FROM model_comparison_results '
                                'WHERE owner=? ORDER BY id DESC LIMIT 1', (owner,)).fetchone()
            if not latest:
                return []
            return [dict(row) for row in db.execute(
                'SELECT * FROM model_comparison_results WHERE owner=? AND comparison_id=? '
                'ORDER BY interval_index, id', (owner, latest['comparison_id']))]


def now_utc():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')
