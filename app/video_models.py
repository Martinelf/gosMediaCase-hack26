from typing import Literal

from pydantic import BaseModel, Field, PrivateAttr


class ClipDescription(BaseModel):
    _raw_response: str = PrivateAttr(default='')
    description: str = Field(min_length=1, max_length=12000)


class TranscriptSegment(BaseModel):
    """Окно распознавания речи: границы окна, а не начало фразы."""
    start_seconds: float
    end_seconds: float
    start: str
    end: str
    text: str


class VideoTranscript(BaseModel):
    """Расшифровка речи всего ролика — отдельный результат, отдельный файл."""
    status: Literal['success', 'empty', 'disabled', 'no_audio', 'error']
    segments: list[TranscriptSegment] = Field(default_factory=list)
    text: str = ''
    timeline: str = ''
    model: str = ''
    device: str = ''
    language: str = 'ru'
    cached: bool = False
    duration_seconds: float = 0
    processing_time_ms: int = 0
    warnings: list[str] = Field(default_factory=list)
