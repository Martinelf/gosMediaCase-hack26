"""Контракт служебного распознавания речи.

Отдельный от версионируемого контракта проверки материалов: этим эндпоинтом
пользуется сервис обработки видео, которому нужен только текст и таймкоды.
"""
from pydantic import BaseModel, Field

from .contract import Segment


class TranscribeResponse(BaseModel):
    contract_version: str = '1.0'
    model: str
    device: str
    duration_sec: float = Field(ge=0)
    language: str = 'ru'
    segments: list[Segment]
    text: str
    cached: bool = False
    warnings: list[str] = Field(default_factory=list)
