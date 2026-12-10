from typing import Literal
from pydantic import Field
from ..documents.reader import normalize
from ..schemas.contract import ContractModel, Check, Segment, AnalyzeRequest
from ..utils.files import ProcessingError


class Evidence(ContractModel):
    segment_id: int = Field(ge=0)
    quote: str = Field(min_length=1)


class Assessment(ContractModel):
    name: Literal['topic', 'region', 'title']
    status: Literal['passed', 'violation', 'review']
    reason: str
    evidence: list[Evidence] = Field(default_factory=list)


class SemanticResult(ContractModel):
    topic: str = ''
    region: str = ''
    summary: str = ''
    assessments: list[Assessment] = Field(default_factory=list)


def ground_assessments(result: SemanticResult, segments: list[Segment], request: AnalyzeRequest) -> list[Check]:
    checks = []
    for name in ('topic', 'region', 'title'):
        matches = [a for a in result.assessments if a.name == name]
        if len(matches) != 1:
            checks.append(Check(name=name, status='review', reason='Модель не вернула однозначный результат проверки.'))
            continue
        assessment = matches[0]
        supplied = {'topic': bool(request.criteria.topics), 'region': bool(request.criteria.region.strip()),
                    'title': bool(request.declared_title.strip())}[name]
        evidence = []
        for item in assessment.evidence:
            if item.segment_id < len(segments):
                segment = segments[item.segment_id]
                if normalize(item.quote) and normalize(item.quote) in normalize(segment.text):
                    evidence.append((segment, item.quote))
        valid = supplied and bool(evidence) and len(evidence) == len(assessment.evidence)
        checks.append(Check(name=name, status=assessment.status if valid else 'review',
                            reason=assessment.reason if valid else 'Нет критерия или подтверждённой дословной цитаты; нужна ручная проверка.',
                            timestamp=evidence[0][0].start if evidence else None,
                            quote=evidence[0][1] if evidence else None))
    return checks


def analyze_semantics(client, request: AnalyzeRequest, segments: list[Segment]):
    if not segments:
        return SemanticResult(), [Check(name='content', status='review', reason='Речь не распознана; содержание по звуку проверить нельзя.')]
    try:
        result = client.generate('media', {'declared_title': request.declared_title,
            'criteria': request.criteria.model_dump(),
            'segments': [{'segment_id': i, **s.model_dump()} for i, s in enumerate(segments)]}, SemanticResult)
        checks = ground_assessments(result, segments, request)
        if not any(c.quote for c in checks):
            result.topic = result.region = result.summary = ''
        return result, checks
    except ProcessingError as exc:
        return SemanticResult(), [Check(name='content', status='error', reason=str(exc))]
