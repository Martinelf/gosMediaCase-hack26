"""Prepare monthly-only batch inputs and present persisted AI verdicts.

This module never decides passed/violation for numeric requirements. /check-batch
is the sole authority. Local unique totals are descriptive statistics only.
"""
from calendar import monthrange
from datetime import date
from decimal import Decimal
from backend.schemas import Criteria, DetailedExtract, GroupRequest, MaterialFact, MonthlyPlan

NUMERIC_CHECKS = {'material_count', 'total_duration'}


def extracted_plans(details: DetailedExtract, month: int, year: int):
    data = details.criteria
    references = {f.reference.model_dump_json(): f.reference for f in details.facts}
    annual = Criteria(region=data.region or '', year=data.year or year,
        material_count=data.material_count, total_duration_sec=data.total_duration_sec,
        min_duration_by_type=data.min_duration_by_type, topics=data.topics, references=list(references.values()))
    # Do not silently assign a schedule for a different year to this report.
    row = data.monthly_schedule.get(str(month), {}) if data.year == year else {}
    def known(key):
        value = row.get(key)
        return value if value is not None and value >= 0 else None
    monthly = MonthlyPlan(material_count=known('total'), total_duration_sec=known('total_duration_sec'))
    return annual, monthly


def unique_media(media):
    unique, groups = [], {}
    for f in media:
        if f.sha256 and f.sha256 in groups:
            groups[f.sha256].append(f)
        else:
            unique.append(f)
            if f.sha256:
                groups[f.sha256] = [f]
    return unique, [items for items in groups.values() if len(items) > 1]


def unique_duration(media):
    return float(sum((Decimal(str((f.result or {}).get('duration_sec', 0))) for f in media if f.status != 'error'), Decimal(0)))


def batch_request(report, media):
    plan = MonthlyPlan.model_validate(report.monthly_plan or {})
    return GroupRequest(materials=[MaterialFact(file_path=f.file_path, sha256=f.sha256,
        duration_sec=(f.result or {}).get('duration_sec') if f.status != 'error' else None,
        status=f.status if f.status in ('passed', 'violation', 'review', 'error') else 'error') for f in media],
        planned_count=plan.material_count if plan.confirmed else None,
        planned_duration_sec=plan.total_duration_sec if plan.confirmed else None,
        period_start=date(report.year, report.month, 1),
        period_end=date(report.year, report.month, monthrange(report.year, report.month)[1]),
        scope_confirmed=plan.confirmed)


def aggregate(report, media):
    if report.status != 'completed':
        return []
    if report.batch_result:
        # Show exactly the persisted service verdicts; never recompute them.
        return [c for c in report.batch_result['checks'] if c['name'] in NUMERIC_CHECKS]
    unique, _ = unique_media(media)
    plan = MonthlyPlan.model_validate(report.monthly_plan or {})
    return [{'name': name, 'status': 'review', 'expected': expected, 'actual': actual,
             'reason': 'Групповая проверка не выполнена. Нужна ручная сверка месячного отчёта; годовой план к месяцу не применяется.'}
            for name, expected, actual in [('material_count', plan.material_count, len(unique)),
                                          ('total_duration', plan.total_duration_sec, unique_duration(unique))]]


def validate_batch(payload, result):
    """Reject contradictory/mismatched responses instead of showing two totals."""
    unique, seen = [], set()
    for m in payload.materials:
        if not m.sha256 or m.sha256 not in seen:
            unique.append(m)
        if m.sha256:
            seen.add(m.sha256)
    facts = {'material_count': (len(unique), payload.planned_count),
             'total_duration': (sum((Decimal(str(m.duration_sec)) for m in unique if m.duration_sec is not None), Decimal(0)),
                                payload.planned_duration_sec)}
    complete = payload.scope_confirmed and all(m.status != 'error' and m.duration_sec is not None and m.sha256 for m in payload.materials)
    for name, (actual, planned) in facts.items():
        checks = [c for c in result.checks if c.name == name]
        if len(checks) != 1:
            raise ValueError(f'Batch response must contain exactly one {name} check')
        c = checks[0]
        if c.actual is None or Decimal(str(c.actual)) != Decimal(str(actual)) or c.expected != planned:
            raise ValueError(f'Batch response does not match submitted {name} facts')
        if (not complete or planned is None) and c.status != 'review':
            raise ValueError('Unconfirmed or incomplete monthly scope must require review')
    if len(unique) < len(payload.materials) and not any(c.name == 'duplicates' and c.status == 'violation' for c in result.checks):
        raise ValueError('Batch response did not acknowledge SHA-256 duplicates')
