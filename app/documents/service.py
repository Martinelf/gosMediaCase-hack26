"""Document orchestration with per-page OCR, saved artifacts and safe diagnostic events."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .readers import read_document
from .ocr import recognize_pdf_page, OcrError
from ..logging_config import logger


def needs_ocr(text: str) -> bool:
    import re
    if len(text.strip()) < 50:
        return True
    if '\ufffd' in text or re.search(r'\b\d{2}\.\d{2}\.[\d\w]{4}\b', text) and re.search(r'\d{2}\.\d{2}\.\d*[A-Za-zА-Яа-я]', text):
        return True
    return False


def _process_document(path: str | Path, *, document_id: str | None = None,
                     artifact_dir: str | Path, ocr_options: dict | None = None,
                     batch_id: str = '', force_pages: set[int] | None = None,
                     table_document: bool = False, ocr_provider=None, progress_callback=None) -> dict:
    """Retain readable pages and retry only requested/missing OCR pages.

    Call from a worker thread; all page operations here are synchronous.
    Raw document content is stored in artifacts, never diagnostic logs.
    """
    from .project import extract_project_criteria
    from .air_certificate import parse_air_certificate
    document = read_document(path, document_id=document_id).to_dict()
    root = Path(artifact_dir) / document['document_id']
    root.mkdir(parents=True, exist_ok=True)
    pages = []
    tables = [t for t in document['tables'] if not t.get('page')]
    for original in document['pages']:
        number = original['page']
        if progress_callback:
            progress_callback(number, len(document['pages']), 'started')
        page = dict(original)
        must_ocr = Path(path).suffix.lower() == '.pdf' and (table_document or needs_ocr(page.get('text', '')) or number in (force_pages or set()))
        if must_ocr:
            provider_key = getattr(ocr_provider, 'page_cache_identity', getattr(ocr_provider, 'cache_identity', 'yandex'))
            provider_tag = hashlib.sha256(provider_key.encode()).hexdigest()[:12]
            saved = root / f'page-{number}-ocr-{provider_tag}.json'
            logger.info('document.ocr_started', extra={'fields': {'batch_id': batch_id, 'document_id': document['document_id'], 'page': number, 'stage': 'ocr'}})
            if saved.exists() and number not in (force_pages or set()):
                try:
                    cached = json.loads(saved.read_text(encoding='utf-8'))
                    if cached.get('status') == 'success':
                        page = cached
                        pages.append(page); tables.extend(page.get('tables', [])); continue
                except (OSError, ValueError):
                    pass
            try:
                recognize = ocr_provider.recognize_pdf_page if ocr_provider else recognize_pdf_page
                result = recognize(path, number, model='table' if table_document else 'page',
                         cache_dir=root / 'cache', force=number in (force_pages or set()), **(ocr_options or {}))
                page = {**page, **result, 'page': number, 'status': 'success', 'method': 'ocr'}
                for table in page.get('tables', []): table['page'] = number
                logger.info('document.ocr_completed', extra={'fields': {'batch_id': batch_id, 'document_id': document['document_id'], 'page': number, 'stage': 'ocr', 'duration_ms': result.get('elapsed_ms'), 'cached': result.get('cached')}})
            except (OcrError, TypeError) as exc:
                page.update(status='error', method='ocr', error_code=getattr(exc, 'code', 'ocr_not_configured'),
                            error=str(exc) if isinstance(exc, OcrError) else 'Не настроены параметры OCR',
                            http_status=getattr(exc, 'http_status', None),
                            provider_request_id=getattr(exc, 'request_id', None), needs_review=True)
                logger.error('document.ocr_failed', extra={'fields': {'batch_id': batch_id, 'document_id': document['document_id'], 'page': number, 'stage': 'ocr', 'http_status': getattr(exc, 'http_status', None), 'error_code': page['error_code']}})
            saved.write_text(json.dumps(page, ensure_ascii=False), encoding='utf-8')
        else:
            page.update(status='success', method='direct')
        pages.append(page)
        tables.extend(page.get('tables', []))
        if progress_callback:
            progress_callback(number, len(document['pages']), page.get('status', 'unknown'))
    document.update(pages=pages, tables=tables, text='\n\n'.join(p.get('text', '') for p in pages),
                    status='partial' if any(p.get('status') == 'error' for p in pages) else 'success')
    if table_document and document['status'] == 'partial':
        from .layout import certificate_word_tables
        layout_tables = certificate_word_tables(path)
        if layout_tables:
            failed_pages = {p['page'] for p in pages if p.get('status') == 'error'}
            document['tables'] = [t for t in tables if t.get('page') not in failed_pages] + [
                t for t in layout_tables if t['page'] in failed_pages]
            document['warnings'].append('OCR не выполнен: использован существующий текстовый слой с координатами; требуется ручная сверка')
    # Fallback tables can be appended after successful later pages; restore
    # document order before joining rows continued across page boundaries.
    document['tables'].sort(key=lambda table: (table.get('page') or 0, table.get('table_index', 0)))
    document['extraction'] = parse_air_certificate(document) if table_document else extract_project_criteria(document)
    if document['status'] == 'partial':
        document['extraction'].setdefault('warnings', []).append('Не все страницы распознаны; извлечение неполно')
        document['extraction']['incomplete'] = True
    target = root / 'document.json'
    target.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding='utf-8')
    return document


def process_document(path: str | Path, *, ocr_backend: str = 'sber', ocr_provider=None,
                     ocr_options: dict | None = None, **kwargs) -> dict:
    """Use Sber for scan OCR by default; Yandex is an explicit legacy option."""
    if ocr_backend not in {'sber', 'yandex'}:
        raise ValueError('Unknown OCR backend')
    if ocr_provider is not None or ocr_backend == 'yandex' or Path(path).suffix.lower() != '.pdf':
        return _process_document(path,ocr_provider=ocr_provider,ocr_options=ocr_options,**kwargs)
    from ..config import Settings, ROOT
    from .sber_ocr import SberScanOCR
    from .sber_tls import prepare_ca
    options=dict(ocr_options or {})
    settings=Settings(_env_file=options.get('env_file',ROOT / '.env'))
    auth_key=options.get('auth_key',settings.sber_auth_key.get_secret_value())
    ca_bundle=options.get('ca_bundle')
    if auth_key:
        ca_bundle=prepare_ca(ca_bundle or ROOT / 'runtime/certs/russian_trusted_root_ca_pem.crt')
    provider=SberScanOCR(auth_key=auth_key,scope=options.get('scope',settings.sber_scope),ca_bundle=ca_bundle)
    try:
        return _process_document(path,ocr_provider=provider,**kwargs)
    finally:
        provider.close()
