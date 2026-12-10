from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / '.env', extra='ignore', validate_assignment=True)

    yandex_api_key: SecretStr = SecretStr('')
    yandex_iam_token: SecretStr = SecretStr('')
    yandex_search_api_key: SecretStr = SecretStr('')
    yandex_ocr_api_key: SecretStr = SecretStr('')
    yandex_folder_id: str = ''
    vision_model: str = 'qwen3.6-35b-a3b'
    answer_model: str = 'qwen3.6-35b-a3b'
    vision_api: Literal['chat_completions', 'responses'] = 'chat_completions'
    answer_api: Literal['chat_completions', 'responses'] = 'responses'
    vision_max_output_tokens: int = Field(32768, ge=256, le=1_000_000)
    answer_max_output_tokens: int = Field(32768, ge=256, le=1_000_000)
    vision_reasoning_effort: Literal['default', 'none', 'low', 'medium', 'high'] = 'none'
    answer_reasoning_effort: Literal['default', 'none', 'low', 'medium', 'high'] = 'none'
    response_format: Literal['json_schema', 'json_object', 'prompt'] = 'json_object'
    yandex_ai_endpoint: str = 'https://ai.api.cloud.yandex.net'
    yandex_search_endpoint: str = 'https://searchapi.api.cloud.yandex.net'
    service_token: SecretStr = SecretStr('')
    log_file: Path = ROOT / 'artifacts/logs/service.log'
    log_level: Literal['DEBUG', 'INFO', 'WARNING', 'ERROR'] = 'DEBUG'
    log_max_bytes: int = Field(100_000_000, ge=1024, le=1_000_000_000)
    log_backup_count: int = Field(10, ge=1, le=100)
    max_upload_mb: int = Field(100, ge=1, le=1024)
    max_image_pixels: int = Field(80_000_000, ge=100, le=80_000_000)
    max_image_edge: int = Field(4096, ge=256, le=4096)
    max_concurrency: int = Field(32, ge=1, le=1024)
    max_queue_wait_seconds: float = Field(3600, gt=0, le=86400)
    rate_limit_per_minute: int = Field(1_000_000, ge=1, le=10_000_000)
    max_provider_calls: int = Field(100_000, ge=1, le=1_000_000)
    provider_connect_timeout_seconds: float = Field(300, gt=0, le=86400)
    provider_connect_retries: int = Field(3, ge=0, le=10)
    provider_retry_base_delay_seconds: float = Field(2, ge=0, le=60)
    provider_timeout_seconds: float = Field(3600, gt=0, le=86400)
    request_timeout_seconds: float = Field(14400, gt=0, le=86400)
    max_provider_response_mb: int = Field(64, ge=1, le=1024)
    cache_ttl_seconds: int = Field(300, ge=0, le=3600)
    cache_max_entries: int = Field(4096, ge=1, le=100_000)
    enable_web_search: bool = True
    enable_reverse_search: bool = True
    enable_ocr: bool = True
    video_max_upload_mb: int = Field(1024, ge=1, le=8192)
    video_max_duration_seconds: float = Field(600, gt=0, le=600)
    video_segment_seconds: float = Field(20, ge=5, le=60)
    video_sample_seconds: float = Field(5, ge=1, le=15)
    video_frames_per_segment: int = Field(8, ge=2, le=16)
    video_frame_edge: int = Field(1024, ge=256, le=2048)
    video_scene_threshold: float = Field(12, gt=0, le=100)
    video_parallelism: int = Field(3, ge=1, le=16)
    video_max_concurrency: int = Field(2, ge=1, le=32)
    video_max_jobs: int = Field(256, ge=1, le=10000)
    video_job_ttl_seconds: int = Field(3600, ge=60, le=86400)
    video_media_timeout_seconds: float = Field(3600, gt=0, le=86400)
    ffmpeg_path: str = 'ffmpeg'
    ffprobe_path: str = 'ffprobe'
    # Расшифровка речи: локальный ai-service с GigaAM, во внешние API аудио не уходит.
    asr_enabled: bool = True
    asr_service_url: str = 'http://127.0.0.1:8001'
    asr_timeout_seconds: float = Field(1800, gt=0, le=86400)
    asr_max_audio_mb: int = Field(256, ge=1, le=4096)
    asr_token: SecretStr = SecretStr('')

    @field_validator('yandex_ai_endpoint', 'yandex_search_endpoint')
    @classmethod
    def secure_endpoint(cls, value):
        parts = urlsplit(value)
        if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError('Provider endpoints must be HTTPS URLs without embedded credentials or query parameters.')
        return value.rstrip('/')

    @field_validator('asr_service_url')
    @classmethod
    def local_asr_endpoint(cls, value):
        # ai-service живёт рядом (loopback/внутренняя сеть), поэтому http допустим,
        # но учётные данные и параметры в URL по-прежнему запрещены.
        parts = urlsplit(value)
        if parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username or parts.password \
                or parts.query or parts.fragment:
            raise ValueError('ASR service URL must be a plain HTTP(S) URL without credentials or query parameters.')
        return value.rstrip('/')

    @property
    def transcription_configured(self) -> bool:
        return bool(self.asr_enabled and self.asr_service_url)

    @property
    def configured(self) -> bool:
        return bool(self.yandex_folder_id and (
            self.yandex_api_key.get_secret_value() or self.yandex_iam_token.get_secret_value()
        ))
