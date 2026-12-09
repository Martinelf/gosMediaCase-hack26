from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, KeepTogether

LABELS = {'passed': 'Соответствует', 'violation': 'Нарушение', 'review': 'Ручная проверка', 'error': 'Ошибка'}
KINDS = {'regulation': 'Постановление', 'agreement': 'Соглашение', 'project': 'Описание проекта',
         'report': 'Письменный отчёт', 'financial': 'Финансовый документ'}
CHECK_LABELS = {'material_count': 'Количество уникальных материалов за месяц',
                'total_duration': 'Хронометраж уникальных материалов за месяц, сек.',
                'duplicates': 'Дубликаты SHA-256', 'report_period': 'Дата публикации и отчётный период'}


def recommendation(report):
    statuses = [c['status'] for c in report['document_checks'] + report['aggregate_checks'] + report.get('batch_checks', [])]
    statuses += [m['status'] for m in report['materials']]
    if report['mode'] != 'real':
        return 'Демонстрационное заключение. Не использовать для решения о предоставлении субсидии: содержимое файлов не анализировалось.'
    if 'violation' in statuses:
        return 'Выявлены несоответствия. Направить материалы специалисту для проверки доказательств и запроса уточнений у получателя субсидии.'
    if 'error' in statuses or 'review' in statuses or not statuses:
        return 'Окончательный вывод отложить: требуется ручная проверка и/или повторная обработка материалов.'
    return 'Автоматические проверки не выявили несоответствий. Итоговое решение принимает уполномоченный специалист.'


def render_pdf(report):
    candidates = [Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'), Path('C:/Windows/Fonts/arial.ttf')]
    font = next((p for p in candidates if p.exists()), None)
    if font is None:
        raise RuntimeError('Install DejaVu Sans fonts for Cyrillic PDF support')
    if 'MediaControl' not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont('MediaControl', str(font)))
    styles = getSampleStyleSheet()
    for name in ('Normal', 'Title', 'Heading1', 'Heading2'):
        styles[name].fontName = 'MediaControl'
        styles[name].leading = 15 if name == 'Normal' else 22
    styles['Normal'].fontSize = 9
    styles.add(ParagraphStyle('Muted', parent=styles['Normal'], textColor=colors.HexColor('#64748b')))
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=42, leftMargin=42, topMargin=44, bottomMargin=44,
                            title='МедиаКонтроль — заключение', author='МедиаКонтроль')
    story = []
    names = {m.get('file_path'): m['title'] + ' (' + m['original_name'] + ')' for m in report['materials']}

    def p(value, style='Normal'):
        story.append(Paragraph(escape(str(value)).replace('\n', '<br/>'), styles[style]))
        story.append(Spacer(1, 6))

    def check(c):
        p(f"{LABELS.get(c['status'], c['status'])} · {CHECK_LABELS.get(c['name'], c['name'])}", 'Heading2')
        if c.get('expected') is not None or c.get('actual') is not None:
            actual = c.get('actual')
            p(f"Ожидается: {c.get('expected') if c.get('expected') is not None else 'Не установлен'} · Фактически: {names.get(actual, actual) if isinstance(actual, str) else actual}")
        reason = c['reason']
        for path, title in names.items():
            if path:
                reason = reason.replace(path, title)
        p(reason)
        if c.get('quote'):
            p(f"Цитата: «{c['quote']}»; таймкод: {c.get('timestamp', '—')} сек.")
        ref = c.get('reference')
        if ref:
            p(f"Основание: {ref['document']} · {ref.get('locator', '')}. {ref.get('quote', '')}", 'Muted')

    p('МедиаКонтроль', 'Title')
    p('Заключение по проверке отчётности СМИ', 'Heading1')
    if report['mode'] != 'real':
        p('ДЕМОНСТРАЦИОННЫЕ ДАННЫЕ. Содержимое загруженных файлов не анализировалось.', 'Heading2')
    p(f"Организация: {report['organization']}")
    p(f"Проект: {report['project']}")
    p(f"Отчётный период: {report['month']:02d}.{report['year']}")
    p(f"Проверка: {report['id']} · Создана: {report['created_at']}", 'Muted')
    p('Проверенные документы', 'Heading1')
    for d in report['documents']:
        p(f"{KINDS[d['kind']]}: {d['original_name']}")
    p('Годовые показатели проекта — справочно', 'Heading1')
    p('Годовой план не применяется к отдельному месячному отчёту.', 'Muted')
    c = report['criteria'] or {}
    for key, label in [('region', 'Регион'), ('year', 'Год'), ('material_count', 'Годовой план, материалов'),
                       ('total_duration_sec', 'Годовой хронометраж, сек.')]:
        p(f"{label}: {c.get(key) if c.get(key) is not None else 'Не указан'}")
    for kind, value in c.get('min_duration_by_type', {}).items():
        p(f'Минимальный хронометраж ({kind}): {value} сек.')
    p('Тематики: ' + ', '.join(c.get('topics', [])))
    for ref in c.get('references', []):
        p(f"Источник: {ref['document']} · {ref.get('locator', '')} · {ref.get('quote', '')}", 'Muted')
    for warning in report['warnings']:
        p(warning, 'Muted')
    p(f"Норматив отчётного месяца {report['month']:02d}.{report['year']}", 'Heading1')
    plan = report.get('monthly_plan') or {}
    p('Период и нормативы подтверждены пользователем.' if plan.get('confirmed') else 'Месячный норматив не подтверждён: требуется ручная проверка.')
    p(f"План месяца, материалов: {plan.get('material_count') if plan.get('material_count') is not None else 'Не установлен'}")
    p(f"План месяца, секунд: {plan.get('total_duration_sec') if plan.get('total_duration_sec') is not None else 'Не установлен'}")
    stats = report['stats']
    p(f"Загружено: {stats['total']} · Уникальных: {stats['unique_total']} · Дубликатов: {stats['duplicates']} · Хронометраж уникальных: {stats['duration_sec']} сек.")
    p('Сравнение с подтверждённым месячным планом', 'Heading1')
    for item in report['aggregate_checks']:
        check(item)
    p('Групповая проверка и дубликаты', 'Heading1')
    if report.get('batch_error') or not report.get('batch_result'):
        p(report.get('batch_error') or 'Групповая проверка не выполнена. Требуется ручная сверка.')
    for group in report.get('duplicate_groups', []):
        p('Одинаковые файлы (учитывается один оригинал): ' + '; '.join(f"{m['title']} ({m['original_name']})" for m in group))
    for item in report.get('batch_checks', []):
        check(item)
    p('Документы и финансовые расчёты', 'Heading1')
    if not report['document_checks']:
        p('ИИ-сервис не предоставил отдельных проверок документов. Требуется сверка специалистом.')
    for item in report['document_checks']:
        check(item)
    p('Результаты проверки материалов', 'Heading1')
    for m in report['materials']:
        p(m['title'], 'Heading1')
        p(f"Файл: {m['original_name']} · Статус: {LABELS.get(m['status'], m['status'])}")
        if m['error']:
            p(m['error'])
        result = m['result']
        if result:
            p(f"Длительность: {result['duration_sec']} сек. · Тематика: {result['topic']}")
            p(result['summary'])
            for item in result['checks']:
                check(item)
    p('Вопросы для ручной проверки', 'Heading1')
    review = [c['reason'] for c in report['document_checks'] + report['aggregate_checks'] + report.get('batch_checks', []) if c['status'] in ('review', 'error')]
    for m in report['materials']:
        if m['status'] in ('review', 'error'):
            review.append(f"{m['title']}: {m['error'] or 'Проверить обоснования и доказательства.'}")
        review += [f"{m['title']}: {c['reason']}" for c in (m['result'] or {}).get('checks', []) if c['status'] in ('review', 'error')]
    for item in review or ['Отдельные вопросы не сформированы. Итоговое решение остаётся за специалистом.']:
        p(item)
    p('Итоговая рекомендация', 'Heading1')
    p(recommendation(report))

    def footer(canvas, document):
        canvas.setFont('MediaControl', 8)
        canvas.setFillColor(colors.HexColor('#64748b'))
        canvas.drawString(42, 24, 'МедиаКонтроль · Автоматизированное заключение')
        canvas.drawRightString(A4[0] - 42, 24, str(document.page))

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
