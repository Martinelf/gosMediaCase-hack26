"""Deterministic fixtures; no document or media analysis is performed."""
import hashlib
from fastapi import FastAPI
from backend.schemas import (DocumentRequest, ExtractResponse, Criteria, Reference,
    CheckDocumentsRequest, CheckDocumentsResponse, Check, AnalyzeRequest,
    AnalyzeResponse, Segment, HealthResponse)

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
