"""GigaChat REST adapter: explicit cloud consent, TLS, token renewal, validated JSON."""
import json
import ssl
import threading
import time
from uuid import uuid4
import httpx
from pydantic import BaseModel, ValidationError
from ..config import Settings, ROOT
from ..utils.files import JsonCache, ProcessingError


class GigaChatClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.token = settings.gigachat_token
        self.expires = float('inf') if self.token else 0
        self.lock = threading.RLock()
        self.cache = JsonCache(settings.cache_root / 'llm')

    @property
    def available(self) -> bool:
        return self.settings.allow_cloud and bool(self.settings.gigachat_credentials or self.settings.gigachat_token)

    def _access_token(self, client: httpx.Client) -> str:
        with self.lock:
            if self.token and time.time() < self.expires - 60:
                return self.token
            if not self.settings.gigachat_credentials:
                raise ProcessingError('Токен GigaChat истёк; обновите GIGACHAT_ACCESS_TOKEN.')
            response = client.post('https://ngw.devices.sberbank.ru:9443/api/v2/oauth',
                headers={'Authorization': f'Basic {self.settings.gigachat_credentials}', 'RqUID': str(uuid4())},
                data={'scope': self.settings.gigachat_scope})
            response.raise_for_status()
            data = response.json()
            self.token, self.expires = data['access_token'], data['expires_at'] / 1000
            return self.token

    def generate(self, prompt_name: str, payload: dict, schema: type[BaseModel]):
        if not self.available:
            raise ProcessingError('GigaChat не настроен или передача данных в облако не разрешена (AI_ALLOW_CLOUD).')
        prompt = (ROOT / 'prompts' / f'{prompt_name}.txt').read_text(encoding='utf-8')
        system = prompt + '\nВерни только JSON по схеме: ' + json.dumps(schema.model_json_schema(), ensure_ascii=False)
        user = json.dumps(payload, ensure_ascii=False)
        if len(user) + len(system) > self.settings.llm_max_chars:
            raise ProcessingError('Превышен размер контекста GigaChat; разделите документы. Текст не обрезался.')
        key = self.cache.key({'prompt': system, 'payload': payload, 'model': self.settings.gigachat_model, 'api': 'v1-2026-12'})
        cached = self.cache.get(key)
        if cached is not None:
            try:
                return schema.model_validate(cached)
            except ValidationError:
                pass
        try:
            context = ssl.create_default_context(cafile=self.settings.gigachat_ca_bundle or None)
        except (OSError, ssl.SSLError) as exc:
            raise ProcessingError('Не удалось загрузить доверенную цепочку сертификатов GIGACHAT_CA_BUNDLE.') from exc
        with httpx.Client(verify=context, timeout=self.settings.llm_timeout, trust_env=False) as client:
            for attempt in range(3):
                try:
                    response = client.post('https://gigachat.devices.sberbank.ru/api/v1/chat/completions',
                        headers={'Authorization': f'Bearer {self._access_token(client)}'},
                        json={'model': self.settings.gigachat_model, 'temperature': 0.0, 'max_tokens': 5000,
                              'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]})
                    if response.status_code == 401 and self.settings.gigachat_credentials and attempt < 2:
                        self.expires = 0
                        continue
                    if response.status_code in {429, 500, 502, 503, 504} and attempt < 2:
                        time.sleep(attempt + 1)
                        continue
                    response.raise_for_status()
                    choice = response.json()['choices'][0]
                    if choice.get('finish_reason') not in {None, 'stop'}:
                        raise ProcessingError('GigaChat не закончил ответ или отказал в обработке.')
                    content = choice['message']['content'].strip()
                    if content.startswith('```'):
                        content = content.split('\n', 1)[1].rsplit('```', 1)[0].strip()
                    value = schema.model_validate_json(content)
                    self.cache.put(key, value.model_dump(mode='json'))
                    return value
                except (ValidationError, ValueError, KeyError, IndexError) as exc:
                    raise ProcessingError('GigaChat вернул невалидный структурированный ответ; нужна ручная проверка.') from exc
                except httpx.HTTPStatusError as exc:
                    raise ProcessingError(f'GigaChat API: HTTP {exc.response.status_code}; проверьте доступ и лимиты.') from exc
                except httpx.RequestError as exc:
                    if attempt == 2:
                        raise ProcessingError('GigaChat недоступен: сеть, сертификаты или таймаут.') from exc
        raise ProcessingError('Не удалось получить ответ GigaChat.')
