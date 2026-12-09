"""Shared, versioned AI contract. Export with python -m backend.export_contracts."""
from typing import Annotated, Literal
from pydantic import BaseModel, Field, ConfigDict, model_validator

Outcome = Literal['passed', 'violation', 'review', 'error']
MediaType = Literal['extended', 'news', 'thematic', 'other']
DocumentKind = Literal['regulation', 'agreement', 'project', 'report', 'financial']


class ContractModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Document(ContractModel):
    kind: DocumentKind
    file_path: str = Field(description='Relative POSIX path inside shared storage; never an absolute path')
    original_name: str


class Reference(ContractModel):
    document: str
    locator: str = ''
    quote: str = ''


class Criteria(ContractModel):
    region: str = ''
    year: int = Field(default=2026, ge=2000, le=2100)
    material_count: int | None = Field(default=None, ge=0)
    total_duration_sec: float | None = Field(default=None, ge=0)
    min_duration_by_type: dict[MediaType, Annotated[float, Field(ge=0)]] = Field(default_factory=dict)
    topics: list[str] = Field(default_factory=list)
    references: list[Reference] = Field(default_factory=list)


class Check(ContractModel):
    name: str
    status: Outcome
    expected: str | float | None = None
    actual: str | float | None = None
    reason: str
    timestamp: float | None = Field(default=None, ge=0)
    quote: str | None = None
    reference: Reference | None = None


class DocumentRequest(ContractModel):
    contract_version: Literal['1.0'] = '1.0'
    report_id: str
    organization: str
    project: str
    month: int = Field(ge=1, le=12)
    year: int = Field(ge=2000, le=2100)
    documents: list[Document]


class ExtractResponse(ContractModel):
    contract_version: Literal['1.0'] = '1.0'
    criteria: Criteria
    warnings: list[str] = Field(default_factory=list)


class CheckDocumentsRequest(DocumentRequest):
    criteria: Criteria


class CheckDocumentsResponse(ContractModel):
    contract_version: Literal['1.0'] = '1.0'
    checks: list[Check]


class AnalyzeRequest(ContractModel):
    contract_version: Literal['1.0'] = '1.0'
    file_path: str
    declared_type: MediaType
    declared_title: str
    criteria: Criteria
    min_duration_sec: float | None = Field(default=None, ge=0)


class Segment(ContractModel):
    start: float = Field(ge=0)
    end: float = Field(ge=0)
    text: str

    @model_validator(mode='after')
    def valid_interval(self):
        if self.end < self.start:
            raise ValueError('end must be greater than or equal to start')
        return self


class AnalyzeResponse(ContractModel):
    contract_version: Literal['1.0'] = '1.0'
    status: Outcome
    duration_sec: float = Field(ge=0)
    topic: str
    summary: str
    transcript: list[Segment]
    checks: list[Check]


class HealthResponse(ContractModel):
    status: Literal['ok'] = 'ok'
    contract_version: Literal['1.0'] = '1.0'
    mode: Literal['mock', 'real']


class ReportCreate(ContractModel):
    organization: str = Field(min_length=1, max_length=300)
    project: str = Field(min_length=1, max_length=500)
    month: int = Field(ge=1, le=12)
    year: int = Field(ge=2000, le=2100)


class MaterialUpdate(ContractModel):
    title: str = Field(min_length=1, max_length=500)
    declared_type: MediaType


class ConfirmCriteria(ContractModel):
    criteria: Criteria
