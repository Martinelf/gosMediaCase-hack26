from pydantic import BaseModel, Field, model_validator

class Segment(BaseModel):
    start: float = Field(ge=0)
    end: float = Field(ge=0)
    text: str

    @model_validator(mode='after')
    def valid_interval(self):
        if self.end < self.start:
            raise ValueError('end must be greater than or equal to start')
        return self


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
