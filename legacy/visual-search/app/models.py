from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

Confidence = Literal['low', 'medium', 'high']


class Observation(BaseModel):
    _raw_response: str = PrivateAttr(default='')
    model_config = ConfigDict(extra='ignore')
    title: str = Field(max_length=250)
    category: Literal['vehicle', 'plant', 'animal', 'building', 'art', 'product',
                      'device', 'document', 'person', 'event', 'other']
    description: str = Field(max_length=3500)
    visible_features: list[str] = Field(default_factory=list, max_length=20)
    visible_text: str = Field(default='', max_length=8000)
    contains_people: bool = True  # Fail closed if the provider omits this field.
    confidence: Confidence = 'low'
    confidence_reason: str = Field(default='', max_length=1000)
    alternatives: list[str] = Field(default_factory=list, max_length=5)
    search_query: str = Field(default='', max_length=400)
    needs_search: bool = True


class PersonMention(BaseModel):
    _raw_response: str = PrivateAttr(default='')
    name: str = Field(default='', max_length=150)
    quote: str = Field(default='', max_length=600)
    relation: Literal['caption', 'nameplate', 'mention', 'unclear'] = 'unclear'
    ambiguous: bool = True


class PersonNameContext(BaseModel):
    name: str
    basis: Literal['user_provided_name', 'visible_text']
    evidence_text: str = ''
    verification: Literal['not_checked', 'name_mentioned_in_sources', 'not_found'] = 'not_checked'
    source_ids: list[str] = Field(default_factory=list)
    explanation: str = ''


class Source(BaseModel):
    id: str
    title: str
    url: str
    kind: Literal['web', 'reverse_image']
    snippet: str = ''


class Fact(BaseModel):
    text: str = Field(max_length=1500)
    basis: Literal['visible', 'source', 'hypothesis']
    source_ids: list[str] = Field(default_factory=list, max_length=10)


class DraftAnswer(BaseModel):
    _raw_response: str = PrivateAttr(default='')
    model_config = ConfigDict(extra='ignore')
    title: str = Field(max_length=250)
    category: str = Field(max_length=100)
    short_description: str = Field(max_length=1000)
    description: str = Field(max_length=8000)
    attributes: dict[str, str] = Field(default_factory=dict, max_length=30)
    confidence: Confidence = 'low'
    confidence_reason: str = Field(min_length=1, max_length=1500)
    alternatives: list[str] = Field(default_factory=list, max_length=5)
    facts: list[Fact] = Field(default_factory=list, max_length=20)
    source_ids: list[str] = Field(default_factory=list, max_length=10)
    related_questions: list[str] = Field(default_factory=list, max_length=5)


class HistoryTurn(BaseModel):
    role: Literal['user', 'assistant']
    content: str = Field(max_length=6000)


class ModelResponse(BaseModel):
    stage: Literal['vision', 'synthesis', 'identity_context']
    text: str
    error_code: str = ''


class AnalysisResult(DraftAnswer):
    _cacheable: bool = PrivateAttr(default=False)
    status: Literal['success', 'partial'] = 'success'
    sources: list[Source] = Field(default_factory=list)
    recognized_text: str = ''
    warnings: list[str] = Field(default_factory=list)
    identity_basis: Literal['not_applicable', 'not_identified', 'user_provided_name', 'visible_text'] = 'not_applicable'
    processing_time_ms: int = 0
    timings_ms: dict[str, int] = Field(default_factory=dict)
    provider_calls: int = 0
    cache_hit: bool = False
    request_id: str = ''
    response_format: Literal['structured', 'text'] = 'structured'
    model_responses: list[ModelResponse] = Field(default_factory=list)
    person_name: PersonNameContext | None = None
