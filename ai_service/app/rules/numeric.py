"""All numerical decisions use Decimal, never language-model arithmetic."""
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal
from pydantic import Field, model_validator
from ..schemas.contract import Check, ContractModel


def dec(value) -> Decimal:
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError('Ожидается десятичное число') from exc
    if not result.is_finite():
        raise ValueError('Число должно быть конечным')
    return result


def overall(checks: list[Check]) -> str:
    statuses = {c.status for c in checks}
    # Failure must be visible to backend aggregate checks; proven violations stay in checks.
    return next((s for s in ('error', 'violation', 'review') if s in statuses), 'passed' if checks else 'review')


def duration_check(actual: float, minimum: float | None) -> Check:
    if minimum is None:
        return Check(name='duration', status='review', actual=actual, reason='Минимальный хронометраж не указан.')
    difference = dec(minimum) - dec(actual)
    return Check(name='duration', status='violation' if difference > 0 else 'passed',
                 expected=minimum, actual=actual,
                 reason=(f'Недостаточно {difference.normalize():f} сек. Сравнение без округления; '
                         'допустимость округления требует согласования.') if difference > 0
                 else 'Минимальный хронометраж соблюдён, без округления.')


def declared_duration_check(actual: float, declared: float | None) -> Check:
    if declared is None:
        return Check(name='declared_duration', status='review', actual=actual, reason='Заявленная длительность отсутствует.')
    return Check(name='declared_duration', status='passed' if dec(actual) == dec(declared) else 'violation',
                 expected=declared, actual=actual, reason=f'Расхождение {abs(dec(actual)-dec(declared)):f} сек.; допуск округления не задан.')


class FinancialRow(ContractModel):
    label: str
    quantity: str | None = None
    unit_price: str | None = None
    amount: str


class FinancialInput(ContractModel):
    rows: list[FinancialRow] = Field(default_factory=list)
    declared_total: str | None = None
    subsidy_limit: str | None = None
    previously_paid: str | None = None
    requested_amount: str | None = None
    complete: bool = False


def financial_checks(data: FinancialInput) -> list[Check]:
    checks = []
    for row in data.rows:
        amount = dec(row.amount)
        if amount < 0 or (row.quantity is not None and dec(row.quantity) < 0) or (row.unit_price is not None and dec(row.unit_price) < 0):
            checks.append(Check(name='financial_row', status='review', actual=row.label,
                                reason='Отрицательная сумма/количество: требуется проверить смысл строки.'))
        elif row.quantity is not None and row.unit_price is not None:
            calculated = dec(row.quantity) * dec(row.unit_price)
            checks.append(Check(name='financial_row', status='passed' if calculated == amount else 'violation',
                                expected=str(calculated), actual=str(amount), reason=f'{row.label}: количество × цена = {calculated:f} руб.'))
    if data.rows and data.declared_total is not None and data.complete:
        total = sum((dec(r.amount) for r in data.rows), Decimal(0))
        checks.append(Check(name='financial_total', status='passed' if total == dec(data.declared_total) else 'violation',
                            expected=str(total), actual=data.declared_total, reason='Пересчитана сумма всех строк расходов.'))
    else:
        checks.append(Check(name='financial_total', status='review', reason='Нет полного перечня расходов и/или заявленного итога.'))
    values = (data.subsidy_limit, data.previously_paid, data.requested_amount)
    if all(x is not None for x in values) and all(dec(x) >= 0 for x in values):
        balance = dec(data.subsidy_limit) - dec(data.previously_paid)
        checks.append(Check(name='subsidy_balance', status='violation' if dec(data.requested_amount) > balance else 'passed',
                            expected=str(balance), actual=data.requested_amount, reason='Запрошенная сумма сопоставлена с доступным остатком субсидии.'))
    else:
        checks.append(Check(name='subsidy_balance', status='review', reason='Неизвестны лимит, предыдущие выплаты или запрошенная сумма.'))
    return checks


class MaterialFact(ContractModel):
    file_path: str
    sha256: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    duration_sec: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    declared_duration_sec: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    published_on: date | None = None
    status: Literal['passed', 'violation', 'review', 'error'] = 'review'


class GroupRequest(ContractModel):
    materials: list[MaterialFact]
    planned_count: int | None = Field(default=None, ge=0)
    planned_duration_sec: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    period_start: date | None = None
    period_end: date | None = None
    scope_confirmed: bool = False
    finances: FinancialInput | None = None

    @model_validator(mode='after')
    def valid_period(self):
        if self.period_start and self.period_end and self.period_start > self.period_end:
            raise ValueError('Начало периода не может быть позже окончания.')
        return self


def group_checks(data: GroupRequest) -> list[Check]:
    checks = []
    groups = defaultdict(list)
    for material in data.materials:
        if material.sha256:
            groups[material.sha256].append(material.file_path)
        else:
            checks.append(Check(name='duplicates', status='review', actual=material.file_path, reason='Хеш не предоставлен.'))
        if material.declared_duration_sec is not None and material.duration_sec is not None:
            checks.append(declared_duration_check(material.duration_sec, material.declared_duration_sec))
        if material.published_on and data.period_start and data.period_end:
            inside = data.period_start <= material.published_on <= data.period_end
            checks.append(Check(name='report_period', status='passed' if inside else 'violation',
                                actual=material.published_on.isoformat(), reason=f'{material.file_path}: период {data.period_start} — {data.period_end}.'))
        else:
            checks.append(Check(name='report_period', status='review', actual=material.file_path,
                                reason='Дата публикации или границы отчётного периода неизвестны; дата файла не используется.'))
    duplicates = [paths for paths in groups.values() if len(paths) > 1]
    checks.append(Check(name='duplicates', status='violation' if duplicates else ('passed' if all(m.sha256 for m in data.materials) and data.materials else 'review'),
                        reason='Точные дубликаты: ' + '; '.join(', '.join(p) for p in duplicates) if duplicates else 'Совпадений известных SHA-256 не обнаружено.'))
    complete = data.scope_confirmed and all(m.status != 'error' and m.duration_sec is not None and m.sha256 for m in data.materials)
    # Identical uploaded files are not separate original materials.
    unique_count = len(data.materials) - sum(len(p) - 1 for p in duplicates)
    unique_materials, seen = [], set()
    for material in data.materials:
        if not material.sha256 or material.sha256 not in seen:
            unique_materials.append(material)
        if material.sha256:
            seen.add(material.sha256)
    for name, actual, planned in [('material_count', unique_count, data.planned_count),
                                   ('total_duration', float(sum((dec(m.duration_sec) for m in unique_materials if m.duration_sec is not None), Decimal(0))), data.planned_duration_sec)]:
        known = complete and planned is not None
        checks.append(Check(name=name, status=('passed' if dec(actual) >= dec(planned) else 'violation') if known else 'review',
                            expected=planned, actual=actual, reason='Сравнение с планом за подтверждённый период.' if known
                            else 'Не подтверждены сопоставимость периода/полнота набора или план; годовой план нельзя применять к месяцу.'))
    if data.finances:
        checks.extend(financial_checks(data.finances))
    return checks
