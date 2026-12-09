"""Deterministic fixtures; no document or media analysis is performed."""
import hashlib
from decimal import Decimal
from fastapi import FastAPI
from backend.schemas import (DocumentRequest, ExtractResponse, Criteria, Reference,
    CheckDocumentsRequest, CheckDocumentsResponse, Check, AnalyzeRequest,
    AnalyzeResponse, Segment, HealthResponse, DetailedExtract, ExtractionDetails, ExtractionFact, GroupRequest)

app = FastAPI(title='МедиаКонтроль — демонстрационный ИИ', version='1.0')


@app.get('/health', response_model=HealthResponse)
def health():
    return HealthResponse(mode='mock')


@app.post('/extract-criteria', response_model=ExtractResponse)
def extract(payload: DocumentRequest):
    return ExtractResponse(criteria=Criteria(region='Красноярский край', year=payload.year,
        material_count=3, total_duration_sec=480,
        min_duration_by_type={'extended': 140, 'news': 70, 'thematic': 660},
        topics=['Образование', 'Экономика', 'Инфраструктура'],
        references=[Reference(document='Соглашение (пример)', locator='п. 2.1', quote='Демонстрационные требования')]),
        warnings=['ДЕМО: критерии взяты из тестового примера. Содержимое загруженных документов не анализировалось.'])


@app.post('/extract-criteria-details', response_model=DetailedExtract)
def extract_details(payload: DocumentRequest):
    basic = extract(payload)
    values = basic.criteria.model_dump(exclude={'references'})
    values.update(material_count=145, total_duration_sec=21300,
                  monthly_schedule={str(m): {'total': 10 if m == 1 else 15 if m == 12 else 12} for m in range(1, 13)})
    return DetailedExtract(criteria=ExtractionDetails(**values), facts=[ExtractionFact(
        field='monthly_schedule', value='{}', reference=Reference(document='График проекта (ДЕМО)', locator='таблица 1',
        quote='Январь: 10 материалов. Месячный хронометраж не установлен.'))], warnings=basic.warnings)


@app.post('/check-batch', response_model=CheckDocumentsResponse)
def check_batch(payload: GroupRequest):
    unique, seen, duplicates = [], set(), []
    for m in payload.materials:
        if m.sha256 and m.sha256 in seen:
            duplicates.append(m.file_path)
        else:
            unique.append(m)
        if m.sha256:
            seen.add(m.sha256)
    complete = payload.scope_confirmed and all(m.sha256 and m.duration_sec is not None and m.status != 'error' for m in payload.materials)
    checks = [Check(name='duplicates', status='violation' if duplicates else 'passed',
                    reason='ДЕМО: дубликаты SHA-256: ' + ', '.join(duplicates) if duplicates else 'ДЕМО: дубликаты SHA-256 не обнаружены.')]
    for name, actual, planned in [('material_count', len(unique), payload.planned_count),
        ('total_duration', float(sum((Decimal(str(m.duration_sec)) for m in unique if m.duration_sec is not None), Decimal(0))), payload.planned_duration_sec)]:
        known = complete and planned is not None
        checks.append(Check(name=name, expected=planned, actual=actual,
            status=('passed' if Decimal(str(actual)) >= Decimal(str(planned)) else 'violation') if known else 'review',
            reason='ДЕМО: сравнение с подтверждённым месячным планом, без дубликатов.' if known else 'ДЕМО: месячный норматив или полнота анализа не подтверждены.'))
    checks += [Check(name='report_period', status='review', actual=m.file_path,
                     reason='ДЕМО: дата публикации не указана.') for m in payload.materials]
    return CheckDocumentsResponse(checks=checks)


@app.post('/check-documents', response_model=CheckDocumentsResponse)
def check_documents(payload: CheckDocumentsRequest):
    return CheckDocumentsResponse(checks=[Check(name='Финансовые расчёты', status='review',
        reason='ДЕМО: требуется сверить первичные документы и финансовый отчёт вручную.',
        reference=Reference(document='Финансовый отчёт (пример)', locator='Раздел расходов'))])


@app.post('/analyze-media', response_model=AnalyzeResponse)
def analyze(payload: AnalyzeRequest):
    index = int(hashlib.sha256(payload.declared_title.encode()).hexdigest()[:8], 16) % 3
    status = ['passed', 'violation', 'review'][index]
    threshold = payload.min_duration_sec
    duration = [165, 65, 195][index]
    checks = [Check(name='Длительность', status='review' if threshold is None else ('passed' if duration >= threshold else 'violation'),
        expected=threshold, actual=duration,
        reason='ДЕМО: пример сопоставления хронометража с требованием.',
        reference=Reference(document='Соглашение (пример)', locator='п. 2.1')),
        Check(name='Тематика', status=status, reason='ДЕМО: пример тематической проверки.',
              timestamp=10, quote='В Красноярске строится новая школа.')]
    if any(c.status == 'violation' for c in checks):
        status = 'violation'
    elif any(c.status == 'review' for c in checks):
        status = 'review'
    return AnalyzeResponse(status=status, duration_sec=duration,
        topic=['Образование', 'Инфраструктура', 'Экономика'][index],
        summary='ДЕМО: пример краткого содержания. Фактическое содержимое файла не анализировалось.',
        transcript=[Segment(start=0, end=9, text='Демонстрационная расшифровка материала.'),
            Segment(start=10, end=18, text='В Красноярске строится новая школа.'),
            Segment(start=20, end=28, text='Проект обсудили с жителями региона.')], checks=checks)
