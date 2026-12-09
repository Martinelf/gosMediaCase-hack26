"""Shared, versioned AI contract. Export with python -m backend.export_contracts."""
from typing import Annotated, Literal
from datetime import date
from pydantic import BaseModel, Field, ConfigDict, model_validator

Outcome = Literal['passed', 'violation', 'review', 'error']
MediaType = Literal['extended', 'news', 'thematic', 'other']
DocumentKind = Literal['regulation', 'agreement', 'project', 'report', 'financial']


class ContractModel(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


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


class ExtractionDetails(ContractModel):
    region: str | None = None
    year: int | None = Field(default=None, ge=2000, le=2100)
    material_count: int | None = Field(default=None, ge=0)
    total_duration_sec: float | None = Field(default=None, ge=0)
    min_duration_by_type: dict[MediaType, float] = Field(default_factory=dict)
    topics: list[str] = Field(default_factory=list)
    monthly_schedule: dict[str, dict[str, int | None]] = Field(default_factory=dict)
    subsidy_amount: str | None = None
    deadline: str | None = None
    reporting_requirements: list[str] = Field(default_factory=list)
    format_counts: dict[str, int] = Field(default_factory=dict)


class ExtractionFact(ContractModel):
    field: Literal['region', 'year', 'material_count', 'total_duration_sec', 'min_duration_by_type',
                   'topics', 'monthly_schedule', 'subsidy_amount', 'deadline', 'reporting_requirements', 'format_counts']
    value: str
    reference: Reference


class DetailedExtract(ContractModel):
    contract_version: Literal['1.0'] = '1.0'
    criteria: ExtractionDetails
    facts: list[ExtractionFact]
    warnings: list[str]


class MonthlyPlan(ContractModel):
    material_count: int | None = Field(default=None, ge=0)
    total_duration_sec: float | None = Field(default=None, ge=0)
    confirmed: bool = False


class MaterialFact(ContractModel):
    file_path: str
    sha256: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    duration_sec: float | None = Field(default=None, ge=0)
    declared_duration_sec: float | None = Field(default=None, ge=0)
    published_on: date | None = None
    status: Outcome = 'review'


class FinancialRow(ContractModel):
    label: str
    quantity: str | None = None
    unit_price: str | None = None
    amount: str


class FinancialInput(ContractModel):
    rows: list[FinancialRow] = Field(default_factory=list)
    declared_total: str | None = None
    subsidy_limit: str | None = None
    previously_paid: str | None = None
    requested_amount: str | None = None
    complete: bool = False


class GroupRequest(ContractModel):
    materials: list[MaterialFact]
    planned_count: int | None = Field(default=None, ge=0)
    planned_duration_sec: float | None = Field(default=None, ge=0)
    period_start: date | None = None
    period_end: date | None = None
    scope_confirmed: bool = False
    finances: FinancialInput | None = None

    @model_validator(mode='after')
    def valid_period(self):
        if self.period_start and self.period_end and self.period_start > self.period_end:
            raise ValueError('period_start must not exceed period_end')
        return self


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
    monthly_plan: MonthlyPlan = Field(default_factory=MonthlyPlan)
