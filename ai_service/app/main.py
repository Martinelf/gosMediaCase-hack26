from contextlib import asynccontextmanager
import importlib.util
import shutil
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from .config import Settings, load_settings
from .service import AnalysisService
from .schemas.contract import (AnalyzeRequest, AnalyzeResponse, DocumentRequest, ExtractResponse,
    CheckDocumentsRequest, CheckDocumentsResponse, HealthResponse)
from .documents.criteria import DetailedExtract
from .rules.numeric import GroupRequest, group_checks
from .utils.files import ProcessingError


def create_app(settings: Settings | None = None):
    service = AnalysisService(settings or load_settings())

    @asynccontextmanager
    async def lifespan(app):
        service.asr.load()
        yield

    app = FastAPI(title='МедиаКонтроль — ИИ-сервис', version='1.0', lifespan=lifespan)
    app.state.service = service

    @app.exception_handler(FileNotFoundError)
    async def missing(request: Request, exc):
        return JSONResponse(status_code=404, content={'detail': 'Файл не найден внутри storage.'})

    @app.exception_handler(ValueError)
    async def invalid(request: Request, exc):
        return JSONResponse(status_code=400, content={'detail': 'Недопустимый путь, формат или значение входных данных.'})

    @app.exception_handler(ProcessingError)
    async def processing(request: Request, exc):
        return JSONResponse(status_code=422, content={'detail': str(exc)})

    @app.get('/health', response_model=HealthResponse)
    def health():
        return HealthResponse(mode='real')

    @app.get('/ready')
    def ready():
        details = {'asr_loaded': service.asr.model is not None, 'asr_error': service.asr.error,
                   'gigachat_configured': service.llm.available,
                   'ffmpeg': bool(shutil.which(service.settings.ffmpeg)),
                   'ffprobe': bool(shutil.which(service.settings.ffprobe)),
                   'pdf': importlib.util.find_spec('fitz') is not None,
                   'docx': True, 'doc': bool(shutil.which(service.settings.soffice))}
        is_ready = all(details[k] for k in ('asr_loaded', 'gigachat_configured', 'ffmpeg', 'ffprobe'))
        return JSONResponse(status_code=200 if is_ready else 503, content={'ready': is_ready, **details})

    @app.post('/extract-criteria', response_model=ExtractResponse)
    def extract(payload: DocumentRequest):
        return service.extract(payload)

    @app.post('/extract-criteria-details', response_model=DetailedExtract)
    def extract_details(payload: DocumentRequest):
        return service.extract(payload, detailed=True)

    @app.post('/check-documents', response_model=CheckDocumentsResponse)
    def documents(payload: CheckDocumentsRequest):
        return service.check_documents(payload)

    @app.post('/analyze-media', response_model=AnalyzeResponse)
    def media(payload: AnalyzeRequest):
        # Bound concurrent pipelines; ASR inference itself is also locked.
        with service.media_lock:
            return service.analyze(payload)

    @app.post('/check-batch', response_model=CheckDocumentsResponse)
    def batch(payload: GroupRequest):
        return CheckDocumentsResponse(checks=group_checks(payload))

    return app


app = create_app()
