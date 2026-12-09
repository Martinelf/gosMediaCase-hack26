from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, BadZipFile
from xml.etree import ElementTree as ET
import re
from ..config import Settings
from ..utils.files import ProcessingError, run_process


def normalize(text: str) -> str:
    return re.sub(r'\s+', ' ', text.replace('\u00a0', ' ')).strip()


@dataclass
class TextBlock:
    locator: str
    text: str


@dataclass
class ReadDocument:
    document: str
    kind: str
    blocks: list[TextBlock] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    tables: list[list[list[str]]] = field(default_factory=list)

    @property
    def text(self) -> str:
        return '\n'.join(f'[{b.locator}] {b.text}' for b in self.blocks)

    def contains(self, quote: str, locator: str = '') -> bool:
        return bool(normalize(quote)) and any(normalize(quote) in normalize(b.text)
                    for b in self.blocks if not locator or b.locator == locator)


def read_document(path: Path, identifier: str, kind: str, settings: Settings) -> ReadDocument:
    result = ReadDocument(document=identifier, kind=kind)
    suffix = path.suffix.lower()
    if suffix == '.doc':
        # Isolated LO profiles prevent concurrent conversions from attaching to an existing process.
        with TemporaryDirectory(prefix='ai-doc-') as tmp:
            profile = (Path(tmp) / 'profile').as_uri()
            run_process([settings.soffice, f'-env:UserInstallation={profile}', '--headless', '--convert-to',
                         'docx', '--outdir', tmp, str(path)], settings.process_timeout)
            converted = Path(tmp) / (path.stem + '.docx')
            if not converted.is_file():
                raise ProcessingError('LibreOffice не смог преобразовать DOC.')
            return read_document(converted, identifier, kind, settings)
    if suffix == '.docx':
        try:
            with ZipFile(path) as archive:
                if sum(i.file_size for i in archive.infolist()) > 100 * 1024**2:
                    raise ProcessingError('Слишком большой распакованный DOCX.')
            try:
                from docx import Document
            except ImportError:
                # OOXML fallback allows offline document extraction without pip.
                return read_ooxml(path, result, settings)
            from docx.table import Table
            from docx.text.paragraph import Paragraph
            doc = Document(path)
            paragraph_number = table_number = 0
            for block in doc.iter_inner_content():
                if isinstance(block, Paragraph):
                    paragraph_number += 1
                    text = normalize(block.text)
                    if text:
                        result.blocks.append(TextBlock(f'абзац {paragraph_number}', text))
                elif isinstance(block, Table):
                    table_number += 1
                    rows = [[normalize(c.text) for c in r.cells] for r in block.rows]
                    result.tables.append(rows)
                    for row_number, row in enumerate(rows, 1):
                        result.blocks.append(TextBlock(f'таблица {table_number}, строка {row_number}', ' | '.join(row)))
        except (BadZipFile, KeyError, ValueError, ET.ParseError, OSError) as exc:
            raise ProcessingError('Не удалось прочитать DOCX.') from exc
    elif suffix == '.pdf':
        try:
            import fitz
        except ImportError as exc:
            raise ProcessingError('Для PDF установите PyMuPDF из requirements.txt.') from exc
        try:
            with fitz.open(path) as doc:
                if doc.needs_pass:
                    raise ProcessingError('PDF защищён паролем.')
                if len(doc) > settings.max_pdf_pages:
                    raise ProcessingError('Превышено допустимое число страниц PDF.')
                for number, page in enumerate(doc, 1):
                    text = normalize(page.get_text(sort=True))
                    if len(text) < 30:
                        if settings.ocr_enabled:
                            try:
                                tp = page.get_textpage_ocr(language='rus+eng', dpi=200, full=True)
                                text = normalize(page.get_text(textpage=tp))
                                result.warnings.append(f'Страница {number}: OCR, проверьте числа и цитаты.')
                            except Exception:
                                result.warnings.append(f'Страница {number}: OCR недоступен, нужна ручная проверка.')
                        else:
                            result.warnings.append(f'Страница {number}: скан/нет читаемого текста; нужна ручная проверка.')
                    if text:
                        result.blocks.append(TextBlock(f'страница {number}', text))
        except (fitz.FileDataError, fitz.EmptyFileError) as exc:
            raise ProcessingError('Не удалось прочитать PDF.') from exc
    elif suffix in {'.txt', '.csv'}:
        try:
            text = path.read_text(encoding='utf-8-sig')
        except UnicodeDecodeError as exc:
            raise ProcessingError('Текстовый документ должен быть в UTF-8.') from exc
        result.blocks = [TextBlock(f'строка {i}', normalize(line)) for i, line in enumerate(text.splitlines(), 1) if normalize(line)]
    else:
        raise ProcessingError('Поддерживаются PDF, DOCX, DOC, TXT и CSV.')
    if len(result.text) > settings.max_document_chars:
        raise ProcessingError('Документ превышает допустимую длину; разделите его на части.')
    if not result.blocks:
        result.warnings.append('В документе нет читаемого текста; нужна ручная проверка.')
    return result


def read_ooxml(path: Path, result: ReadDocument, settings: Settings) -> ReadDocument:
    ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    with ZipFile(path) as archive:
        xml = archive.read('word/document.xml')
    if b'<!DOCTYPE' in xml or b'<!ENTITY' in xml:
        raise ProcessingError('XML с DTD не поддерживается.')
    body = ET.fromstring(xml).find(f'{ns}body')
    if body is None:
        raise ProcessingError('В DOCX отсутствует тело документа.')
    pnum = tnum = 0
    def text(node):
        return normalize(' '.join(''.join(t.text or '' for t in p.iter(f'{ns}t')) for p in node.iter(f'{ns}p')))
    for node in body:
        if node.tag == f'{ns}p':
            pnum += 1
            value = text(node)
            if value:
                result.blocks.append(TextBlock(f'абзац {pnum}', value))
        elif node.tag == f'{ns}tbl':
            tnum += 1
            rows = [[text(c) for c in r.findall(f'{ns}tc')] for r in node.findall(f'{ns}tr')]
            result.tables.append(rows)
            for number, row in enumerate(rows, 1):
                result.blocks.append(TextBlock(f'таблица {tnum}, строка {number}', ' | '.join(row)))
    if len(result.text) > settings.max_document_chars:
        raise ProcessingError('Документ превышает допустимую длину.')
    if not result.blocks:
        result.warnings.append('В документе нет читаемого текста; нужна ручная проверка.')
    return result
