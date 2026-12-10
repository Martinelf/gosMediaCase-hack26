"""Shared, serializable contracts for document/media checks.

Execution states describe work; CheckStatus describes a verdict. Unknown source
values stay None. Extra source data is retained for forward-compatible artifacts.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

CheckStatus = Literal['passed', 'failed', 'needs_review', 'not_run', 'error']
ExecutionStatus = Literal['queued', 'running', 'completed', 'partial', 'failed', 'cancelled', 'interrupted']
ComparisonOperator = Literal['min', 'exact', 'max']


class Contract(BaseModel):
    model_config = ConfigDict(extra='allow', from_attributes=True)


class SourceRef(Contract):
    document_id: str | None = None
    document: str | None = None
    page: int | None = Field(default=None, ge=1)
    row: int | None = Field(default=None, ge=1)
    cell: int | None = Field(default=None, ge=1)
    table_index: int | None = Field(default=None, ge=0)
    quote: str = ''
    file_id: str | None = None
    segment_id: str | None = None
    frame_id: str | None = None
    start_seconds: float | None = Field(default=None, ge=0)
    end_seconds: float | None = Field(default=None, ge=0)
    timestamp_seconds: float | None = Field(default=None, ge=0)
    bounding_box: dict[str, Any] | None = None


class DocumentTable(Contract):
    table_index: int = 0
    page: int | None = None
    rows: list[list[str | None]] = Field(default_factory=list)
    cells: list[dict[str, Any]] = Field(default_factory=list)


class DocumentPage(Contract):
    page: int = Field(ge=1)
    text: str = ''
    tables: list[DocumentTable] = Field(default_factory=list)
    status: Literal['success', 'error', 'needs_review'] = 'success'
    method: Literal['direct', 'ocr', 'converted'] = 'direct'
    raw: dict[str, Any] | None = None
    warnings: list[str] = Field(default_factory=list)
    error_code: str | None = None


class DocumentText(Contract):
    document_id: str
    name: str = ''
    relative_path: str = ''
    sha256: str = ''
    mime_type: str = ''
    role: str | None = None
    pages: list[DocumentPage] = Field(default_factory=list)
    tables: list[DocumentTable] = Field(default_factory=list)
    text: str = ''
    warnings: list[str] = Field(default_factory=list)


class ProjectRequirement(Contract):
    requirement_id: str | None = None
    kind: str = 'duration'
    format: str | None = None
    operator: ComparisonOperator = 'min'
    value: float | int | None = None
    unit: str | None = None
    scope: Literal['material', 'month', 'project', 'period'] = 'material'
    month: int | None = Field(default=None, ge=1, le=12)
    year: int | None = None
    source: SourceRef | None = None
    raw_value: str | None = None


class ProjectCriteria(Contract):
    document_id: str
    project_id: str | None = None
    criteria: list[ProjectRequirement] = Field(default_factory=list)
    formats: dict[str, dict[str, Any]] = Field(default_factory=dict)
    themes: list[Any] = Field(default_factory=list)
    period: dict[str, Any] | None = None
    monthly_plan: list[dict[str, Any]] = Field(default_factory=list)
    repeat_conditions: list[dict[str, Any]] = Field(default_factory=list)
    totals: list[dict[str, Any]] = Field(default_factory=list)
    raw_text: str = ''
    warnings: list[str] = Field(default_factory=list)


class AirBroadcast(Contract):
    date: str | None = None
    time: str | None = None
    raw: str | None = None
    source: SourceRef | None = None


class AirRow(Contract):
    # Parsers populate a deterministic ID from document_id + row locator. Never
    # use row_number alone when combining multiple certificates.
    row_id: str | None = None
    row_number: int | None = None
    document_id: str | None = None
    source_folder: str = ''
    theme: str | None = None
    format: str | None = None
    duration_seconds: float | None = Field(default=None, ge=0)
    duration_raw: str | None = None
    main_air_date: str | None = None
    main_air_time: str | None = None
    repeats: list[AirBroadcast] = Field(default_factory=list)
    source: SourceRef | None = None
    continuation_sources: list[SourceRef] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class AirCertificate(Contract):
    document_id: str
    source_folder: str = ''
    month: int | None = Field(default=None, ge=1, le=12)
    year: int | None = None
    project: str | None = None
    agreement: str | None = None
    rows: list[AirRow] = Field(default_factory=list)
    totals: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class MediaAnalysis(Contract):
    file_id: str
    relative_path: str
    sha256: str = ''
    status: Literal['queued', 'running', 'success', 'partial', 'error', 'cancelled'] = 'queued'
    duration_seconds: float | None = Field(default=None, ge=0)
    transcription: dict[str, Any] | None = None
    transcript: str = ''
    transcript_segments: list[dict[str, Any]] = Field(default_factory=list)
    description: str = ''
    frame_segments: list[dict[str, Any]] = Field(default_factory=list)
    sampled_frames: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: dict[str, Any] | None = None

    @classmethod
    def from_video_result(cls, *, file_id: str, relative_path: str, result: Any,
                          sha256: str = '') -> 'MediaAnalysis':
        value = result.model_dump() if hasattr(result, 'model_dump') else dict(result)
        transcription = value.get('transcription') or {}
        segments = [{**s, 'segment_id': f'{file_id}:speech:{i}', 'file_id': file_id}
                    for i, s in enumerate(transcription.get('segments', []))]
        frame_segments = value.get('segments', [])
        frames = []
        for si, segment in enumerate(frame_segments):
            for fi, timestamp in enumerate(segment.get('frame_times', [])):
                frames.append({'file_id': file_id, 'frame_id': f'{file_id}:frame:{si}:{fi}',
                               'timestamp_seconds': timestamp,
                               'description': segment.get('description', ''),
                               'description_scope': 'segment'})
        return cls(file_id=file_id, relative_path=relative_path, sha256=sha256,
                   status=value.get('status', 'success'), duration_seconds=value.get('duration_seconds'),
                   transcription=transcription or None, transcript=transcription.get('text', ''), transcript_segments=segments,
                   description=value.get('description', ''), frame_segments=frame_segments,
                   sampled_frames=frames, warnings=value.get('warnings', []),
                   transcription_status=transcription.get('status'), error=value.get('error'))


class MatchCandidate(Contract):
    row_id: str
    row_number: int | None = None
    score: float = Field(ge=0, le=1)
    reasons: list[str] = Field(default_factory=list)


class MaterialMatch(Contract):
    file_id: str
    relative_path: str = ''
    row_id: str | None = None
    candidates: list[MatchCandidate] = Field(default_factory=list)
    status: Literal['unmatched', 'suggested', 'ambiguous', 'confirmed'] = 'unmatched'
    confirmed: bool = False
    decision_source: dict[str, Any] | None = None
    decision_history: list[dict[str, Any]] = Field(default_factory=list)


class CheckResult(Contract):
    check_id: str = 'semantic'
    batch_id: str | None = None
    requirement_id: str | None = None
    object_ids: list[str] = Field(default_factory=list)
    status: CheckStatus
    reason: str = ''
    expected: Any = None
    observed: Any = None
    source: SourceRef | None = None
    evidence_refs: list[SourceRef | dict[str, Any]] = Field(default_factory=list)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    norm_refs: list[dict[str, Any]] = Field(default_factory=list)
    coverage: dict[str, Any] = Field(default_factory=dict)
    limitations: list[str] = Field(default_factory=list)
    missing_inputs: list[str] = Field(default_factory=list)


class InputFile(Contract):
    file_id: str
    relative_path: str
    sha256: str = ''
    name: str = ''
    category: Literal['project', 'materials'] = 'materials'
    kind: str = 'unsupported'
    disposition: Literal['ready', 'ignored', 'unsupported', 'duplicate'] = 'ready'
    reason: str = ''
    role: str | None = None
    mime_type: str | None = None
    size_bytes: int = Field(default=0, ge=0)
    execution_status: ExecutionStatus = 'queued'
    duplicate_of: str | None = None
    error: dict[str, Any] | None = None


class Batch(Contract):
    batch_id: str
    execution_status: ExecutionStatus = 'queued'
    month: int | None = Field(default=None, ge=1, le=12)
    year: int | None = None
    complete_upload: bool = False
    all_files_processed: bool = False
    created_at: datetime | None = None
    files: list[InputFile] = Field(default_factory=list)


class BatchResult(Contract):
    batch: Batch | None = None
    verdict: CheckStatus = 'not_run'
    batch_id: str
    execution_status: ExecutionStatus = 'completed'
    checks: list[CheckResult] = Field(default_factory=list)
    issues: list[CheckResult] = Field(default_factory=list)
    coverage: dict[str, Any] = Field(default_factory=dict)
    limitations: list[str] = Field(default_factory=list)
    matches: list[MaterialMatch] = Field(default_factory=list)
    documents: list[DocumentText] = Field(default_factory=list)
    media: list[MediaAnalysis] = Field(default_factory=list)
    project: ProjectCriteria | None = None
    certificates: list[AirCertificate] = Field(default_factory=list)
