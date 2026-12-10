from dataclasses import dataclass, field
from pathlib import Path
import os
ROOT = Path(__file__).resolve().parent.parent

def enabled(name: str, default: str = 'false') -> bool:
    return os.getenv(name, default).lower() in {'1', 'true', 'yes'}


@dataclass
class Settings:
    cache_root: Path = field(default_factory=lambda: Path(os.getenv('AI_CACHE_ROOT', str(ROOT / 'runtime/asr-cache'))).resolve())
    ffmpeg: str = field(default_factory=lambda: os.getenv('FFMPEG_BIN', 'ffmpeg'))
    ffprobe: str = field(default_factory=lambda: os.getenv('FFPROBE_BIN', 'ffprobe'))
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


def load_settings() -> Settings:
    from dotenv import load_dotenv
    load_dotenv(ROOT / '.env', override=False)
    return Settings()
