"""Page-scoped Yandex Vision OCR with a content-addressed response cache."""

from __future__ import annotations

import base64
import hashlib
import json
import time
import io
from pathlib import Path
from typing import Any, Literal

import httpx

OCR_URL = "https://ai.api.cloud.yandex.net/ocr/v1/recognizeText"


class OcrError(RuntimeError):
    def __init__(self, code: str, message: str, *, http_status: int | None = None,
                 request_id: str | None = None):
        super().__init__(message)
        self.code, self.http_status = code, http_status
        self.request_id = request_id


def _cache_key(image: bytes, model: str, language_codes: tuple[str, ...]) -> str:
    h = hashlib.sha256()
    h.update(image)
    h.update(json.dumps([model, language_codes], ensure_ascii=False).encode())
    return h.hexdigest()


def recognize_page(image: bytes, *, folder_id: str, api_key: str = "", iam_token: str = "",
                   model: Literal["page", "table"] = "page", language_codes: tuple[str, ...] = ("ru",),
                   cache_dir: str | Path | None = None, timeout_seconds: float = 90,
                   max_image_bytes: int = 10 * 1024 * 1024,
                   force: bool = False,
                   client: httpx.Client | None = None) -> dict[str, Any]:
    """Synchronously OCR one rasterized page. Credentials are never returned or logged."""
    if model not in {"page", "table"}:
        raise ValueError("model must be 'page' or 'table'")
    if len(image) > max_image_bytes:
        raise OcrError("page_too_large", f"Изображение страницы превышает {max_image_bytes} байт")
    from PIL import Image, UnidentifiedImageError
    try:
        with Image.open(io.BytesIO(image)) as raster:
            if raster.width * raster.height > 20_000_000:
                raise OcrError('page_too_many_pixels', 'Изображение страницы превышает 20 миллионов пикселей')
    except (UnidentifiedImageError, OSError) as exc:
        raise OcrError('invalid_page_image', 'Изображение страницы повреждено') from exc
    if not folder_id or not (api_key or iam_token):
        raise OcrError("ocr_not_configured", "Для Yandex Vision нужны folder_id и API key или IAM token")
    key = _cache_key(image, model, language_codes)
    cached_path = Path(cache_dir) / f"{key}.json" if cache_dir else None
    if cached_path and cached_path.exists() and not force:
        try:
            value = json.loads(cached_path.read_text(encoding="utf-8"))
            value["cached"] = True
            return value
        except (OSError, json.JSONDecodeError):
            pass
    headers = {"x-folder-id": folder_id, "Content-Type": "application/json"}
    headers["Authorization"] = f"Api-Key {api_key}" if api_key else f"Bearer {iam_token}"
    body = {"mimeType": "PNG", "languageCodes": list(language_codes), "model": model,
            "content": base64.b64encode(image).decode("ascii")}
    own_client = client is None
    session = client or httpx.Client(timeout=timeout_seconds)
    started = time.monotonic()
    try:
        response = session.post(OCR_URL, headers=headers, json=body)
    except httpx.TimeoutException as exc:
        raise OcrError("ocr_timeout", "Истекло время ожидания Yandex Vision OCR") from exc
    except httpx.HTTPError as exc:
        raise OcrError("ocr_transport_error", f"Ошибка соединения с Yandex Vision: {type(exc).__name__}") from exc
    finally:
        if own_client:
            session.close()
    if response.is_error:
        # Provider bodies can contain request metadata; avoid forwarding them into user-visible errors.
        code = {401: 'ocr_unauthenticated', 403: 'ocr_access_denied',
                429: 'ocr_rate_limited'}.get(response.status_code, 'ocr_provider_error')
        message = ('Нет доступа к Vision OCR: проверьте роль ai.vision.user на каталоге и область API-ключа '
                   'yc.ai.vision.execute или yc.ai.foundationModels.execute') if response.status_code == 403 else f'Yandex Vision вернул HTTP {response.status_code}'
        request_id = response.headers.get('x-request-id') or response.headers.get('x-server-trace-id')
        raise OcrError(code, message, http_status=response.status_code, request_id=request_id)
    try:
        raw = response.json()
    except ValueError as exc:
        raise OcrError("ocr_invalid_response", "Yandex Vision вернул некорректный JSON") from exc
    result = raw.get("result", raw)
    annotation = result.get("textAnnotation", result)
    pages = annotation.get("pages", [])
    blocks, lines = list(annotation.get("blocks", [])), []
    for page in pages:
        for block in page.get("blocks", []):
            blocks.append(block)
            for line in block.get("lines", []):
                lines.append(line)
    for block in annotation.get("blocks", []):
        lines.extend(block.get("lines", []))
    text = annotation.get("fullText") or "\n".join(
        "".join(word.get("text", "") for word in line.get("words", [])) for line in lines)
    tables = []
    for ti, table in enumerate(annotation.get("tables", [])):
        cells = table.get("cells", [])
        row_count = int(table.get("rowCount", 0))
        col_count = int(table.get("columnCount", 0))
        rows = [[""] * col_count for _ in range(row_count)]
        for cell in cells:
            ri, ci = int(cell.get("rowIndex", 0)), int(cell.get("columnIndex", 0))
            if 0 <= ri < row_count and 0 <= ci < col_count:
                rows[ri][ci] = cell.get("text", "")
        tables.append({"table_index": ti, "rows": rows, "cells": cells,
                       "boundingBox": table.get("boundingBox")})
    value = {"model": model, "text": text, "tables": tables, "pages": pages, "blocks": blocks,
             "lines": lines, "raw": raw, "cached": False,
             "elapsed_ms": round((time.monotonic() - started) * 1000)}
    if cached_path:
        cached_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cached_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        tmp.replace(cached_path)
    return value


def recognize_pdf_page(path: str | Path, page_number: int, **kwargs: Any) -> dict[str, Any]:
    """Render and OCR exactly one page; OCR APIs are never given a multi-page PDF."""
    from .readers import render_pdf_page
    dpi = int(kwargs.pop("dpi", 180))
    image = render_pdf_page(path, page_number, dpi=dpi)
    return recognize_page(image, **kwargs)


def recognize_pdf(path: str | Path, *, max_pages: int = 100, max_page_bytes: int = 10 * 1024 * 1024,
                  model: Literal["page", "table"] = "table", **kwargs: Any) -> dict[str, Any]:
    """OCR each PDF page independently; individual failures do not hide successful pages."""
    try:
        import fitz
    except ImportError as exc:
        raise OcrError("pdf_render_engine_missing", "Для рендеринга PDF установите PyMuPDF") from exc
    doc = fitz.open(path)
    if doc.page_count > max_pages:
        raise OcrError("too_many_pages", f"В документе {doc.page_count} страниц, предел — {max_pages}")
    result = {"document": str(path), "model": model, "pages": []}
    for page_number in range(1, doc.page_count + 1):
        try:
            page = doc[page_number - 1]
            pix = page.get_pixmap(matrix=fitz.Matrix(180 / 72, 180 / 72), alpha=False)
            image = pix.tobytes("png")
            if len(image) > max_page_bytes:
                raise OcrError("page_too_large", f"Страница превышает {max_page_bytes} байт")
            page_result = recognize_page(image, model=model, max_image_bytes=max_page_bytes, **kwargs)
            for table in page_result.get("tables", []):
                table["page"] = page_number
            result["pages"].append({"page": page_number, "status": "success", **page_result})
        except OcrError as exc:
            result["pages"].append({"page": page_number, "status": "error", "error_code": exc.code,
                                    "http_status": exc.http_status, "message": str(exc)})
        except Exception as exc:
            result["pages"].append({"page": page_number, "status": "error",
                                    "error_code": "ocr_page_error", "message": type(exc).__name__})
    result["text"] = "\n\n".join(p.get("text", "") for p in result["pages"] if p["status"] == "success")
    result["tables"] = [t for p in result["pages"] for t in p.get("tables", [])]
    return result
