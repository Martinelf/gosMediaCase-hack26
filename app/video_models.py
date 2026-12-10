from typing import Literal

from pydantic import BaseModel, Field, PrivateAttr


class ClipDescription(BaseModel):
    _raw_response: str = PrivateAttr(default='')
    description: str = Field(min_length=1, max_length=12000)


class VideoSegment(BaseModel):
    start_seconds: float
    end_seconds: float
    start: str
    end: str
    description: str
    status: Literal['success', 'raw', 'error'] = 'success'
    frame_times: list[float] = Field(default_factory=list)
    raw_response: str = ''
    warning: str = ''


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


class VideoResult(BaseModel):
    status: Literal['success', 'partial']
    duration_seconds: float
    segments: list[VideoSegment]
    description: str
    transcription: VideoTranscript
    files: dict[str, str] = Field(default_factory=dict)
    sampled_frames: int
    scene_changes: int
    provider_calls: int
    usage: dict
    processing_time_ms: int
    warnings: list[str] = Field(default_factory=list)


class VideoJobStatus(BaseModel):
    job_id: str
    request_id: str
    status: Literal['queued', 'preparing', 'analyzing', 'completed', 'partial', 'failed', 'cancelled']
    completed_segments: int = 0
    total_segments: int = 0
    elapsed_seconds: float = 0
    result: VideoResult | None = None
    error: dict | None = None
