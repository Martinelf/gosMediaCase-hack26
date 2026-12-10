"""PDF and Excel reports for a finished folder check (the same data the UI shows)."""
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

STATUS_LABELS = {'green': 'Соответствует', 'yellow': 'Есть недочёты', 'red': 'Не соответствует', 'pending': 'Не проверено'}
VERDICT_LABELS = {'green': 'Все сюжеты соответствуют', 'yellow': 'Есть замечания',
                  'red': 'Есть несоответствия'}
MODEL_LABELS = {'yandex': 'Алиса (Яндекс)', 'sber': 'GigaChat Pro'}
DECISION_LABELS = {'match': 'Соответствует', 'mismatch': 'Не соответствует', 'uncertain': 'Нужна проверка'}
MEDIA_LABELS = {'video': 'только видео', 'audio': 'только аудио', 'both': 'комплексно (видео и аудио)'}
MODELS_LABELS = {'yandex': 'Алиса', 'sber': 'GigaChat Pro', 'both': 'Алиса и GigaChat Pro'}
INK = {'green': '#1b6b2f', 'yellow': '#8a5a00', 'red': '#a32017', 'pending': '#555555'}
TINT = {'green': '#e3f4e6', 'yellow': '#fff1cc', 'red': '#fde3df', 'pending': '#eeeeee'}


def seconds_text(value):
    if value is None:
        return '—'
    value = float(value)
    return f'{int(value) // 60}:{int(value) % 60:02d}'


def _find_font(names):
    for base in ('C:/Windows/Fonts', '/usr/share/fonts/truetype/dejavu', '/usr/share/fonts/truetype/liberation'):
        for name in names:
            candidate = Path(base) / name
            if candidate.exists():
                return candidate
    return None


def _register_fonts():
    regular = _find_font(['arial.ttf', 'DejaVuSans.ttf', 'LiberationSans-Regular.ttf'])
    if not regular:
        raise RuntimeError('Для русского PDF не найден шрифт Unicode.')
    bold = _find_font(['arialbd.ttf', 'DejaVuSans-Bold.ttf', 'LiberationSans-Bold.ttf']) or regular
    pdfmetrics.registerFont(TTFont('FolderRegular', str(regular)))
    pdfmetrics.registerFont(TTFont('FolderBold', str(bold)))
    return 'FolderRegular', 'FolderBold'


def render_folder_pdf(result: dict, thumbs_dir: Path | None = None) -> bytes:
    regular, bold = _register_fonts()
    base = ParagraphStyle('base', fontName=regular, fontSize=9.5, leading=13)
    small = ParagraphStyle('small', parent=base, fontSize=8.5, leading=11, textColor=colors.HexColor('#555555'))
    title = ParagraphStyle('title', parent=base, fontName=bold, fontSize=20, leading=24, spaceAfter=4)
    h2 = ParagraphStyle('h2', parent=base, fontName=bold, fontSize=13, leading=16, spaceBefore=10, spaceAfter=4)
    strong = ParagraphStyle('strong', parent=base, fontName=bold)

    def p(text, style=base):
        return Paragraph(escape(str(text if text is not None else '')).replace('\n', '<br/>'), style)

    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm,
                            topMargin=14 * mm, bottomMargin=14 * mm, title='Заключение по сюжетам')
    width = A4[0] - 32 * mm
    story = [p('Заключение по сюжетам', title)]
    options = result.get('options', {})
    story.append(p(f'Режим: {MEDIA_LABELS.get(options.get("media"), "—")} · модели: '
                   f'{MODELS_LABELS.get(options.get("models"), "—")}', small))
    if result.get('finished_at'):
        story.append(p(f'Завершено: {result["finished_at"].replace("T", " ")} UTC', small))
    story.append(Spacer(1, 6))

    verdict = result.get('verdict') or 'yellow'
    banner = Table([[p(VERDICT_LABELS.get(verdict, verdict), ParagraphStyle(
        'banner', parent=base, fontName=bold, fontSize=14, leading=18, textColor=colors.HexColor(INK[verdict])))]],
        colWidths=[width])
    banner.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), colors.HexColor(TINT[verdict])),
                                ('BOX', (0, 0), (-1, -1), 0.8, colors.HexColor(INK[verdict])),
                                ('LEFTPADDING', (0, 0), (-1, -1), 10), ('TOPPADDING', (0, 0), (-1, -1), 8),
                                ('BOTTOMPADDING', (0, 0), (-1, -1), 8)]))
    story.append(banner)
    summary = result.get('summary') or {}
    story.append(Spacer(1, 4))
    story.append(p(f'Соответствуют: {summary.get("green", 0)} · есть недочёты: {summary.get("yellow", 0)} · '
                   f'не соответствуют: {summary.get("red", 0)} · всего строк: {len(result.get("rows", []))}'))
    for warning in result.get('warnings', []):
        story.append(p('• ' + warning, small))
    if result.get('remap_suggestions'):
        story.append(p('Возможные перепутанные файлы', h2))
        for item in result['remap_suggestions']:
            story.append(p(f'• {item["file"]} (сейчас №{item["current_number"]}) → подходит к №{item["suggested_number"]}: '
                           f'{item.get("actual_topic", "")} — {item.get("reason", "")}', small))

    story.append(p('Сводная таблица', h2))
    header = [p(x, strong) for x in ('№', 'Файл', 'Тема', 'Справка', 'Файл, мин', 'Заключение')]
    table_rows = [header]
    for row in result.get('rows', []):
        status = row.get('status', 'pending')
        table_rows.append([p(row['number']), p(row.get('file') or '—'), p(row.get('theme') or '—', small),
                           p(row.get('duration_raw') or seconds_text(row.get('expected_seconds'))),
                           p(seconds_text(row.get('actual_seconds'))),
                           p(STATUS_LABELS.get(status, status), ParagraphStyle(
                               f'st-{status}', parent=strong, textColor=colors.HexColor(INK.get(status, '#555555'))))])
    summary_table = Table(table_rows, colWidths=[9 * mm, 20 * mm, width - 9 * mm - 20 * mm - 56 * mm, 16 * mm, 17 * mm, 23 * mm],
                          repeatRows=1)
    style = [('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#c9c9c9')),
             ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#eef2f7')),
             ('VALIGN', (0, 0), (-1, -1), 'TOP')]
    for index, row in enumerate(result.get('rows', []), start=1):
        style.append(('BACKGROUND', (5, index), (5, index), colors.HexColor(TINT.get(row.get('status'), '#eeeeee'))))
    summary_table.setStyle(TableStyle(style))
    story.append(summary_table)

    story.append(p('Подробно по сюжетам', h2))
    for row in result.get('rows', []):
        status = row.get('status', 'pending')
        block = []
        head = Table([[p(f'№ {row["number"]} · {row.get("file") or "файл не найден"}', ParagraphStyle(
            'rowhead', parent=base, fontName=bold, fontSize=11, textColor=colors.HexColor(INK.get(status, '#555555')))),
            p(STATUS_LABELS.get(status, status), ParagraphStyle('rowstatus', parent=strong, alignment=2,
                                                                  textColor=colors.HexColor(INK.get(status, '#555555'))))]],
            colWidths=[width - 40 * mm, 40 * mm])
        head.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), colors.HexColor(TINT.get(status, '#eeeeee'))),
                                  ('TOPPADDING', (0, 0), (-1, -1), 5), ('BOTTOMPADDING', (0, 0), (-1, -1), 5)]))
        block += [head, Spacer(1, 3), p(row.get('theme') or 'Тема не распознана')]
        if row.get('headline'):
            block.append(p('Вывод: ' + row['headline'], strong))
        block.append(p(f'Эфир: {row.get("date") or "—"} {row.get("time") or ""} · хронометраж: в справке '
                       f'{row.get("duration_raw") or seconds_text(row.get("expected_seconds"))}, '
                       f'файл {seconds_text(row.get("actual_seconds"))}', small))
        for note in row.get('details', []):
            block.append(p('• ' + note, small))
        for model, answer in (row.get('models') or {}).items():
            block.append(Spacer(1, 3))
            block.append(p(f'{MODEL_LABELS.get(model, model)} — {DECISION_LABELS.get(answer.get("status"), answer.get("status"))}', strong))
            block.append(p(answer.get('reason') or '', base))
            for item in answer.get('evidence') or []:
                block.append(p('— ' + item, small))
        images = []
        for thumb in (row.get('thumbnails') or [])[:6]:
            try:
                path = Path(thumbs_dir or '') / f'{row["number"]}_{thumb["url"].rsplit("/", 1)[-1]}.jpg'
                reader = ImageReader(str(path))
                iw, ih = reader.getSize()
                w = 28 * mm
                images.append([Image(str(path), width=w, height=w * ih / iw), p(seconds_text(thumb['time']), small)])
            except Exception:
                continue
        if images:
            cells = [[Table([[img], [cap]]) for img, cap in images]]
            strip = Table(cells, hAlign='LEFT')
            block += [Spacer(1, 4), strip]
        block.append(Spacer(1, 10))
        story.append(KeepTogether(block[:6]))
        story.extend(block[6:])
    if result.get('extras'):
        story.append(p('Файлы вне справки (не анализировались)', h2))
        story.append(p(', '.join(result['extras'])))
    doc.build(story)
    return output.getvalue()


def render_folder_xlsx(result: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    fills = {k: PatternFill('solid', fgColor=v.lstrip('#')) for k, v in TINT.items()}
    head_fill = PatternFill('solid', fgColor='9E382C')
    wrap = Alignment(wrap_text=True, vertical='top')

    def put(sheet, row, column, value, bold=False, fill=None, color=None):
        cell = sheet.cell(row=row, column=column, value=value)
        if isinstance(value, str):
            cell.data_type = 's'  # never evaluate model text as a formula
        cell.alignment = wrap
        if bold or color:
            cell.font = Font(bold=bold, color=color)
        if fill:
            cell.fill = fill
        return cell

    def header(sheet, titles, widths):
        for index, (title, width) in enumerate(zip(titles, widths), start=1):
            cell = put(sheet, 1, index, title, bold=True, fill=head_fill, color='FFFFFF')
            cell.alignment = Alignment(wrap_text=True, vertical='center')
            sheet.column_dimensions[get_column_letter(index)].width = width
        sheet.freeze_panes = 'A2'

    book = Workbook()
    overview = book.active
    overview.title = 'Сводка'
    options = result.get('options', {})
    verdict = result.get('verdict') or 'yellow'
    summary = result.get('summary') or {}
    lines = [('Заключение', VERDICT_LABELS.get(verdict, verdict)),
             ('Режим проверки', MEDIA_LABELS.get(options.get('media'), '—')),
             ('Модели', MODELS_LABELS.get(options.get('models'), '—')),
             ('Соответствуют', summary.get('green', 0)), ('Есть недочёты', summary.get('yellow', 0)),
             ('Не соответствуют', summary.get('red', 0)), ('Всего строк', len(result.get('rows', []))),
             ('Начало (UTC)', (result.get('started_at') or '').replace('T', ' ')),
             ('Окончание (UTC)', (result.get('finished_at') or '').replace('T', ' ')),
             ('Файлы вне справки', ', '.join(result.get('extras', [])) or '—')]
    for index, (name, value) in enumerate(lines, start=1):
        put(overview, index, 1, name, bold=True)
        cell = put(overview, index, 2, value)
        if name == 'Заключение':
            cell.fill = fills[verdict]
            cell.font = Font(bold=True, color=INK[verdict].lstrip('#'))
    for offset, warning in enumerate(result.get('warnings', []), start=len(lines) + 2):
        put(overview, offset, 1, 'Предупреждение', bold=True)
        put(overview, offset, 2, warning)
    overview.column_dimensions['A'].width = 24
    overview.column_dimensions['B'].width = 80

    stories = book.create_sheet('Сюжеты')
    header(stories, ['№', 'Файл', 'Тема по справке', 'Эфир', 'Хронометраж по справке', 'Справка, сек',
                     'Файл, сек', 'Заключение', 'Вывод', 'Алиса', 'Обоснование Алисы', 'GigaChat Pro',
                     'Обоснование GigaChat', 'Замечания'],
           [5, 12, 46, 16, 14, 11, 11, 18, 40, 16, 50, 16, 50, 50])
    for index, row in enumerate(result.get('rows', []), start=2):
        status = row.get('status', 'pending')
        models = row.get('models') or {}
        yandex, sber = models.get('yandex') or {}, models.get('sber') or {}
        values = [row['number'], row.get('file') or '—', row.get('theme') or '',
                  f'{row.get("date") or ""} {row.get("time") or ""}'.strip(), row.get('duration_raw') or '',
                  row.get('expected_seconds'), row.get('actual_seconds'), STATUS_LABELS.get(status, status),
                  row.get('headline') or '', DECISION_LABELS.get(yandex.get('status'), '—') if yandex else '—',
                  yandex.get('reason') or '', DECISION_LABELS.get(sber.get('status'), '—') if sber else '—',
                  sber.get('reason') or '', '\n'.join(row.get('details', []))]
        for column, value in enumerate(values, start=1):
            put(stories, index, column, value, fill=fills.get(status) if column == 8 else None)
    stories.auto_filter.ref = f'A1:{get_column_letter(14)}{max(2, len(result.get("rows", [])) + 1)}'

    evidence = book.create_sheet('Доказательства')
    header(evidence, ['№', 'Файл', 'Модель', 'Заключение модели', 'Доказательство (таймкод и цитата)'],
           [5, 12, 18, 18, 110])
    line = 2
    for row in result.get('rows', []):
        for model, answer in (row.get('models') or {}).items():
            items = answer.get('evidence') or ['—']
            for item in items:
                for column, value in enumerate([row['number'], row.get('file') or '—', MODEL_LABELS.get(model, model),
                                                DECISION_LABELS.get(answer.get('status'), answer.get('status')), item], start=1):
                    put(evidence, line, column, value)
                line += 1
    output = BytesIO()
    book.save(output)
    return output.getvalue()
