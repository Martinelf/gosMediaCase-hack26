"""Render the same structured result shown by the API as a Unicode PDF."""
from io import BytesIO
import json
from pathlib import Path
from xml.sax.saxutils import escape
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer

def render_pdf(result):
    fonts = [Path('C:/Windows/Fonts/arial.ttf'), Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf')]
    font = next((p for p in fonts if p.exists()), None)
    if not font: raise RuntimeError('Для русского PDF не найден шрифт Unicode.')
    pdfmetrics.registerFont(TTFont('ReportUnicode', str(font)))
    styles = getSampleStyleSheet()
    for style in styles.byName.values(): style.fontName = 'ReportUnicode'
    output = BytesIO()
    doc = SimpleDocTemplate(output, title='Результат проверки медиапакета')
    story = []
    def paragraph(text, style='Normal'):
        story.append(Paragraph(escape(str(text)).replace('\n','<br/>'), styles[style]))
        story.append(Spacer(1, 7))
    paragraph('Результат проверки медиапакета', 'Title')
    paragraph(f'Пакет: {result.batch.batch_id}   Период: {str(result.batch.year) + '-' + str(result.batch.month).zfill(2)}')
    paragraph(f'Состояние: {result.batch.execution_status}   Вердикт: {result.verdict}')
    paragraph('Покрытие: ' + ', '.join(f'{k}: {v}' for k,v in result.coverage.items()))
    paragraph('Состав пакета', 'Heading2')
    for f in result.batch.files: paragraph(f'{f.relative_path} — {f.disposition if f.disposition != 'ready' else f.execution_status}. {f.reason}')
    paragraph('Проверки', 'Heading2')
    for check in result.checks:
        paragraph(f'{check.check_id}: {check.status}. {check.reason}')
        if check.expected is not None or check.observed is not None: paragraph(f'Заявлено: {check.expected}; обнаружено: {check.observed}')
        for evidence in check.evidence_refs: paragraph('Основание: ' + json.dumps(evidence.model_dump(exclude_none=True) if hasattr(evidence, 'model_dump') else evidence, ensure_ascii=False))
    paragraph('Ограничения', 'Heading2')
    for item in result.limitations: paragraph(item)
    doc.build(story)
    return output.getvalue()
