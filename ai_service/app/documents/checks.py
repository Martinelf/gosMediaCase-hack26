from datetime import date
from decimal import InvalidOperation
import re
from .reader import ReadDocument
from .criteria import local_facts, numeric_grounded
from ..schemas.contract import Check, CheckDocumentsRequest, Reference
from ..rules.numeric import FinancialInput, FinancialRow, financial_checks, dec


def money(text: str) -> str | None:
    text = re.sub(r'\s|₽|руб\.?', '', text.lower()).replace(',', '.')
    return text if re.fullmatch(r'\d+(?:\.\d{1,2})?', text) else None


def finances_from_tables(document: ReadDocument) -> list[Check]:
    """Only explicit quantity/price/amount tables. Blank example forms are unknown."""
    checks = []
    for table_number, table in enumerate(document.tables, 1):
        header_index, columns = None, {}
        for index, row in enumerate(table[:5]):
            found = {}
            for col, cell in enumerate(row):
                cell = cell.lower()
                if 'количеств' in cell:
                    found['quantity'] = col
                if re.search(r'цена|стоимость единиц', cell):
                    found['unit_price'] = col
                if re.search(r'сумма|всего.*руб', cell):
                    found['amount'] = col
            if all(key in found for key in ('quantity', 'unit_price', 'amount')):
                header_index, columns = index, found
                break
        if header_index is None:
            continue
        rows, total, complete, refs = [], None, True, []
        for row_number, row in enumerate(table[header_index+1:], header_index+2):
            text = ' | '.join(row)
            if not any(row):
                complete = False
                continue
            if re.search(r'итого|всего', text, re.I):
                if len(row) > columns['amount']:
                    total = money(row[columns['amount']])
                if total is None:
                    complete = False
                continue
            if max(columns.values()) >= len(row):
                complete = False
                continue
            values = {key: money(row[col]) for key, col in columns.items()}
            if not all(v is not None for v in values.values()):
                complete = False
                continue
            label = next((cell for i, cell in enumerate(row) if i not in columns.values() and cell and not cell.isdigit()), f'строка {row_number}')
            rows.append(FinancialRow(label=label, **values))
            refs.append(Reference(document=document.document, locator=f'таблица {table_number}, строка {row_number}', quote=text))
        data = FinancialInput(rows=rows, declared_total=total, complete=complete)
        numeric = [c for c in financial_checks(data) if c.name != 'subsidy_balance']
        row_checks = [c for c in numeric if c.name == 'financial_row']
        for check, ref in zip(row_checks, refs):
            check.reference = ref
        for check in numeric:
            if check.name == 'financial_total':
                check.reference = Reference(document=document.document, locator=f'таблица {table_number}', quote='')
        checks.extend(numeric)
    return checks


def check_documents(request: CheckDocumentsRequest, documents: list[ReadDocument], read_checks: list[Check]) -> list[Check]:
    checks = list(read_checks)
    kinds = {d.kind for d in documents if d.blocks}
    for kind, label in [('agreement', 'соглашение'), ('project', 'описание проекта'), ('report', 'отчёт'), ('financial', 'финансовые документы')]:
        checks.append(Check(name=f'document_{kind}', status='passed' if kind in kinds else 'review',
                            reason=f'Предоставлено: {label}.' if kind in kinds else f'Не предоставлено/не прочитано: {label}. Необходимость и комплектность требуют проверки.'))
    financial = []
    for doc in documents:
        if doc.kind == 'financial':
            financial.extend(finances_from_tables(doc))
    if not financial:
        financial.append(Check(name='financial_total', status='review', reason='Заполненная таблица расходов с количеством, ценой и суммой не найдена. Шаблон не считается финансовым отчётом.'))
    checks.extend(financial)
    # Only unambiguous explicitly labelled balances. No previous payments -> unknown, never zero.
    limits = set()
    for fact in local_facts(documents):
        if fact.field == 'subsidy_amount':
            import json
            value = json.loads(fact.value)
            if numeric_grounded(fact, value):
                limits.add(str(value))
    values = {'subsidy_limit': next(iter(limits)) if len(limits) == 1 else None,
              'previously_paid': None, 'requested_amount': None}
    for key, pattern in [('previously_paid', r'(?:ранее\s+выплачено|предыдущие\s+выплаты)\s*[:=]\s*([\d\s]+(?:[,.]\d{1,2})?)\s*руб'),
                         ('requested_amount', r'(?:к\s+возмещению|запрошено)\s*[:=]\s*([\d\s]+(?:[,.]\d{1,2})?)\s*руб')]:
        found = set()
        for doc in documents:
            if doc.kind in {'financial', 'report'}:
                for block in doc.blocks:
                    found.update(money(m[1]) for m in re.finditer(pattern, block.text, re.I))
        found.discard(None)
        values[key] = next(iter(found)) if len(found) == 1 else None
    checks.extend(c for c in financial_checks(FinancialInput(**values)) if c.name == 'subsidy_balance')
    periods = 0
    for doc in documents:
        if doc.kind not in {'report', 'financial'}:
            continue
        for block in doc.blocks:
            match = re.search(r'отч[её]тный\s+период\s*[:—-]?\s*(\d{2})\.(\d{4})\b', block.text, re.I)
            if match:
                periods += 1
                month, year = int(match[1]), int(match[2])
                valid = 1 <= month <= 12 and 2000 <= year <= 2100
                checks.append(Check(name='report_period', status=('passed' if (month, year) == (request.month, request.year) else 'violation') if valid else 'review',
                    expected=f'{request.month:02}.{request.year}', actual=f'{month:02}.{year}',
                    reason='Сопоставлен явно указанный отчётный период.',
                    reference=Reference(document=doc.document, locator=block.locator, quote=match[0])))
    if not periods:
        checks.append(Check(name='report_period', status='review', reason='Явный отчётный период ММ.ГГГГ не найден. Даты подписания и даты файлов не считаются периодом отчёта.'))
    return checks
