from dataclasses import dataclass, field
from pathlib import Path
import os

ROOT = Path(__file__).resolve().parents[1]


def enabled(name: str, default: str = 'false') -> bool:
    return os.getenv(name, default).lower() in {'1', 'true', 'yes'}


@dataclass
class Settings:
    storage_root: Path = field(default_factory=lambda: Path(os.getenv('AI_STORAGE_ROOT', str(ROOT.parent / 'storage'))).resolve())
    cache_root: Path = field(default_factory=lambda: Path(os.getenv('AI_CACHE_ROOT', str(ROOT / '.cache'))).resolve())
    ffmpeg: str = field(default_factory=lambda: os.getenv('FFMPEG_BIN', 'ffmpeg'))
    ffprobe: str = field(default_factory=lambda: os.getenv('FFPROBE_BIN', 'ffprobe'))
    soffice: str = field(default_factory=lambda: os.getenv('SOFFICE_BIN', 'soffice'))
    asr_enabled: bool = field(default_factory=lambda: enabled('AI_ASR_ENABLED', 'true'))
    asr_model: str = field(default_factory=lambda: os.getenv('GIGAAM_MODEL', 'v3_e2e_ctc'))
    asr_local_only: bool = field(default_factory=lambda: enabled('GIGAAM_LOCAL_ONLY', 'true'))
    asr_device: str = field(default_factory=lambda: os.getenv('GIGAAM_DEVICE', 'cpu'))
    asr_language: str = field(default_factory=lambda: os.getenv('GIGAAM_LANGUAGE', 'ru'))
    chunk_sec: float = field(default_factory=lambda: float(os.getenv('GIGAAM_CHUNK_SECONDS', '29')))
    process_timeout: int = 180
    max_media_sec: float = 7200
    transcribe_max_bytes: int = field(default_factory=lambda: int(os.getenv('AI_TRANSCRIBE_MAX_BYTES', str(256 * 1024**2))))
    transcribe_token: str = field(default_factory=lambda: os.getenv('AI_TRANSCRIBE_TOKEN', ''))
    max_file_bytes: int = 2 * 1024**3
    max_document_chars: int = 250_000
    max_pdf_pages: int = 300
    ocr_enabled: bool = field(default_factory=lambda: enabled('AI_OCR_ENABLED'))
    allow_cloud: bool = field(default_factory=lambda: enabled('AI_ALLOW_CLOUD'))
    gigachat_credentials: str = field(default_factory=lambda: os.getenv('GIGACHAT_CREDENTIALS', ''))
    gigachat_token: str = field(default_factory=lambda: os.getenv('GIGACHAT_ACCESS_TOKEN', ''))
    gigachat_model: str = field(default_factory=lambda: os.getenv('GIGACHAT_MODEL', 'GigaChat-2'))
    gigachat_ca_bundle: str = field(default_factory=lambda: os.getenv('GIGACHAT_CA_BUNDLE', ''))
    gigachat_scope: str = field(default_factory=lambda: os.getenv('GIGACHAT_SCOPE', 'GIGACHAT_API_PERS'))
    llm_max_chars: int = 45_000
    llm_timeout: float = 120


def load_settings() -> Settings:
    from dotenv import load_dotenv
    load_dotenv(ROOT / '.env', override=False)
    return Settings()
