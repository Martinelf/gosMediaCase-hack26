"""Read DOCX and PDF documents while retaining page/table structure.

Optional PDF engines are imported only when needed. Legacy binary DOC files are
converted with LibreOffice when installed; strings are never scraped from DOC.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET


class DocumentReadError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class DocumentText:
    document_id: str
    name: str
    sha256: str
    mime_type: str
    pages: list[dict[str, Any]] = field(default_factory=list)
    tables: list[dict[str, Any]] = field(default_factory=list)
    text: str = ""
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _docx_text(path: Path) -> tuple[str, list[dict[str, Any]]]:
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    try:
        with zipfile.ZipFile(path) as archive:
            root = ET.fromstring(archive.read("word/document.xml"))
    except (OSError, KeyError, zipfile.BadZipFile, ET.ParseError) as exc:
        raise DocumentReadError("invalid_docx", f"Не удалось прочитать DOCX: {exc}") from exc
    paragraphs: list[str] = []
    tables: list[dict[str, Any]] = []
    body = root.find("w:body", ns)
    if body is None:
        raise DocumentReadError("invalid_docx", "В DOCX отсутствует тело документа")
    for element in body:
        if element.tag.endswith("}p"):
            value = "".join(node.text or "" for node in element.findall(".//w:t", ns))
            if value.strip():
                paragraphs.append(value)
        elif element.tag.endswith("}tbl"):
            rows = []
            for row in element.findall("w:tr", ns):
                cells = []
                for cell in row.findall("w:tc", ns):
                    cell_paras = ["".join(t.text or "" for t in p.findall(".//w:t", ns))
                                  for p in cell.findall("w:p", ns)]
                    cells.append("\n".join(v for v in cell_paras if v))
                rows.append(cells)
            tables.append({"table_index": len(tables), "rows": rows})
    return "\n".join(paragraphs), tables


def _pdf(path: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    try:
        import fitz  # PyMuPDF
    except ImportError:
        fitz = None
    if fitz:
        doc = fitz.open(path)
        pages = []
        for i, page in enumerate(doc):
            text = page.get_text("text")
            tables = []
            try:
                for ti, table in enumerate(page.find_tables().tables):
                    tables.append({"page": i + 1, "table_index": ti, "rows": table.extract()})
            except Exception:
                pass
            pages.append({"page": i + 1, "text": text, "tables": tables})
        return pages, [t for p in pages for t in p["tables"]]
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise DocumentReadError("pdf_engine_missing", "Для PDF установите PyMuPDF или pypdf") from exc
    reader = PdfReader(str(path))
    pages = [{"page": i + 1, "text": page.extract_text() or "", "tables": []}
             for i, page in enumerate(reader.pages)]
    return pages, []


def read_document(path: str | Path, *, document_id: str | None = None,
                  libreoffice: str | None = None) -> DocumentText:
    source = Path(path)
    if not source.is_file():
        raise DocumentReadError("file_missing", f"Файл не найден: {source}")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    suffix = source.suffix.lower()
    doc_id = document_id or digest[:24]
    if suffix == ".docx":
        text, tables = _docx_text(source)
        return DocumentText(doc_id, source.name, digest,
                            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                            [{"page": 1, "text": text}], tables, text)
    if suffix == ".pdf":
        pages, tables = _pdf(source)
        return DocumentText(doc_id, source.name, digest, "application/pdf", pages, tables,
                            "\n\n".join(p["text"] for p in pages))
    if suffix == ".doc":
        binary = libreoffice or shutil.which("soffice") or shutil.which("libreoffice")
        if not binary:
            raise DocumentReadError("doc_converter_missing",
                                    "Формат DOC требует установленного LibreOffice; бинарный DOC не разбирался")
        with tempfile.TemporaryDirectory(prefix="doc-convert-") as temp_dir:
            result = subprocess.run([binary, "--headless", "--convert-to", "docx", "--outdir",
                                     temp_dir, str(source)], capture_output=True, text=True, timeout=120)
            converted = Path(temp_dir) / f"{source.stem}.docx"
            if result.returncode or not converted.exists():
                raise DocumentReadError("doc_conversion_failed", "Не удалось преобразовать DOC через LibreOffice")
            text, tables = _docx_text(converted)
        return DocumentText(doc_id, source.name, digest, "application/msword",
                            [{"page": 1, "text": text}], tables, text,
                            ["DOC прочитан после преобразования LibreOffice в DOCX"])
    raise DocumentReadError("unsupported_document", f"Формат {suffix or '(без расширения)'} не поддерживается")


def render_pdf_page(path: str | Path, page_number: int, *, dpi: int = 180) -> bytes:
    """Render a single 1-based PDF page as PNG for page-scoped OCR."""
    try:
        import fitz
    except ImportError as exc:
        raise DocumentReadError("pdf_render_engine_missing", "Для рендеринга PDF установите PyMuPDF") from exc
    doc = fitz.open(path)
    if page_number < 1 or page_number > doc.page_count:
        raise DocumentReadError("page_out_of_range", f"В PDF нет страницы {page_number}")
    pix = doc[page_number - 1].get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72), alpha=False)
    return pix.tobytes("png")
