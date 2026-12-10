from threading import RLock
from pathlib import Path
from .config import Settings
from .schemas.contract import (AnalyzeRequest, AnalyzeResponse, Check, DocumentRequest, CheckDocumentsRequest,
                                CheckDocumentsResponse)
from .schemas.asr import TranscribeResponse
from .documents.reader import read_document
from .documents.criteria import extract_details, contract_response
from .documents.checks import check_documents
from .transcription.media import probe, GigaAMTranscriber, transcript_text
from .llm.client import GigaChatClient
from .llm.semantic import analyze_semantics
from .rules.numeric import duration_check, overall
from .utils.files import storage_path, ProcessingError


class AnalysisService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.asr = GigaAMTranscriber(settings)
        self.llm = GigaChatClient(settings)
        self.media_lock = RLock()

    def path(self, relative):
        return storage_path(self.settings.storage_root, relative, self.settings.max_file_bytes)

    def read_documents(self, request: DocumentRequest):
        # Reject invalid paths before doing any extraction or cloud requests.
        paths = [(d, self.path(d.file_path)) for d in request.documents]
        documents, warnings, checks = [], [], []
        seen = set()
        for descriptor, path in paths:
            if descriptor.file_path in seen:
                warnings.append(f'{descriptor.file_path}: документ передан повторно, прочитан один раз.')
                continue
            seen.add(descriptor.file_path)
            try:
                doc = read_document(path, descriptor.file_path, descriptor.kind, self.settings)
                documents.append(doc)
                for warning in doc.warnings:
                    warnings.append(f'{descriptor.original_name}: {warning}')
                    checks.append(Check(name='document_read', status='review', actual=descriptor.file_path, reason=warning))
            except ProcessingError as exc:
                warnings.append(f'{descriptor.original_name}: {exc}')
                checks.append(Check(name='document_read', status='review', actual=descriptor.file_path, reason=str(exc)))
        if not paths:
            warnings.append('Документы не предоставлены.')
        return documents, warnings, checks

    def extract(self, request: DocumentRequest, detailed=False):
        documents, warnings, _ = self.read_documents(request)
        result = extract_details(request, documents, self.llm, warnings)
        return result if detailed else contract_response(result, request)

    def check_documents(self, request: CheckDocumentsRequest):
        documents, _, checks = self.read_documents(request)
        return CheckDocumentsResponse(checks=check_documents(request, documents, checks))

    def transcribe_file(self, path: Path):
        """Полная расшифровка присланного файла: используется сервисом обработки видео."""
        if not self.settings.asr_enabled:
            raise ProcessingError('Распознавание речи отключено (AI_ASR_ENABLED=false).')
        self.asr.load()
        if self.asr.model is None:
            raise ProcessingError(self.asr.error or 'GigaAM ещё не загружена.')
        info = probe(path, self.settings)
        if not any(stream.get('codec_type') == 'audio' for stream in info.streams):
            raise ProcessingError('В файле нет аудиодорожки — распознавать нечего.')
        segments, cached = self.asr.transcribe(path, info)
        return TranscribeResponse(model=self.settings.asr_model, device=self.settings.asr_device,
                                  language=self.settings.asr_language,
                                  duration_sec=info.duration_sec, segments=segments,
                                  text=transcript_text(segments), cached=cached,
                                  warnings=[] if segments else ['Речь не распознана: в аудио нет различимой речи.'])

    def analyze(self, request: AnalyzeRequest):
        path = self.path(request.file_path)
        try:
            info = probe(path, self.settings)
        except ProcessingError as exc:
            return AnalyzeResponse(status='error', duration_sec=0, topic='', summary='', transcript=[],
                                    checks=[Check(name='media_probe', status='error', reason=str(exc))])
        minimum = request.min_duration_sec
        if minimum is None:
            minimum = request.criteria.min_duration_by_type.get(request.declared_type)
        checks = [duration_check(info.duration_sec, minimum),
                  Check(name='sha256', status='passed', actual=info.sha256, reason='SHA-256 фактического файла; для поиска точных дубликатов.')]
        try:
            segments, cached = self.asr.transcribe(path, info)
            checks.append(Check(name='transcription', status='passed' if segments else 'review',
                actual='cache' if cached else 'GigaAM', reason='Таймкоды обозначают окна распознавания с границами преимущественно в паузах, а не точное начало цитаты. Анализируется только звук.'))
            semantic, semantic_checks = analyze_semantics(self.llm, request, segments)
            checks.extend(semantic_checks)
            return AnalyzeResponse(status=overall(checks), duration_sec=info.duration_sec, topic=semantic.topic,
                                   summary=semantic.summary, transcript=segments, checks=checks)
        except ProcessingError as exc:
            checks.append(Check(name='transcription', status='error', reason=str(exc)))
            return AnalyzeResponse(status='error', duration_sec=info.duration_sec, topic='', summary='',
                                   transcript=[], checks=checks)
