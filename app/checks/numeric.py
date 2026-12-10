"""Deterministic checks for media duration, certificate arithmetic and completeness."""

from __future__ import annotations

from datetime import date
from typing import Any

STATUSES = {"passed", "failed", "needs_review", "not_run", "error"}


def _check(check_id: str, status: str, reason: str, **fields: Any) -> dict[str, Any]:
    if status not in STATUSES:
        raise ValueError(status)
    return {"check_id": check_id, "status": status, "reason": reason, **fields}


def check_duration(*, file_id: str, row_id: str, actual_seconds: float | None,
                   declared_seconds: float | None, minimum_seconds: float | None = None,
                   tolerance_seconds: float = 0.0) -> list[dict[str, Any]]:
    if tolerance_seconds < 0:
        raise ValueError("tolerance_seconds must be non-negative")
    checks = []
    if actual_seconds is None:
        return [_check("duration_minimum", "not_run", "Фактическая длительность неизвестна",
                       object_ids=[file_id, row_id])]
    if minimum_seconds is not None:
        status = "passed" if actual_seconds >= minimum_seconds else "needs_review" if actual_seconds + tolerance_seconds >= minimum_seconds else "failed"
        checks.append(_check("duration_minimum", status,
                             "Фактическая длительность проверена без округления вверх",
                             object_ids=[file_id, row_id], expected={"operator": "min", "value": minimum_seconds, "unit": "seconds"},
                             observed={"value": actual_seconds, "unit": "seconds"},
                             tolerance={"value": tolerance_seconds, "source": "explicit configuration"}))
    if declared_seconds is not None:
        delta = round(actual_seconds - declared_seconds, 3)
        status = "passed" if abs(delta) <= tolerance_seconds else "needs_review"
        checks.append(_check("duration_vs_certificate", status,
                             "Разница зафиксирована; сама по себе не доказывает умышленное искажение",
                             object_ids=[file_id, row_id], expected={"value": declared_seconds, "unit": "seconds"},
                             observed={"value": actual_seconds, "unit": "seconds"},
                             difference_seconds=delta, tolerance_seconds=tolerance_seconds))
    return checks


def check_monthly_plan(*, required: dict[str, int], rows: list[dict[str, Any]],
                       complete_upload: bool, all_files_processed: bool,
                       matched_originals: set[str] | None = None) -> list[dict[str, Any]]:
    """Count original certificate rows only; repeat broadcasts remain nested on each row."""
    originals = matched_originals or set()
    results = []
    for fmt, minimum in required.items():
        relevant = [r for r in rows if r.get("format") == fmt]
        # Certificate counts are observations. File coverage is a separate condition.
        observed = len(relevant)
        enough_coverage = complete_upload and all_files_processed
        status = "needs_review" if not enough_coverage else "passed" if observed >= minimum else "failed"
        reason = ("Число оригинальных строк достигло плана" if status == "passed" else
                  "Полный комплект обработан, число оригинальных строк ниже плана" if status == "failed" else
                  "Неполный комплект или необработанные файлы не доказывают невыполнение месячного плана")
        results.append(_check("monthly_format_quota", status, reason,
                              expected={"operator": "min", "value": minimum, "unit": "stories", "format": fmt},
                              observed={"value": observed, "unit": "stories", "format": fmt},
                              coverage={"complete_upload": complete_upload, "all_files_processed": all_files_processed,
                                        "matched_originals": len(originals)}))
    return results


def check_certificate_totals(rows: list[dict[str, Any]], reported_total: int | None,
                             *, totals_source: Any = None) -> dict[str, Any]:
    if reported_total is None:
        return _check("certificate_total", "needs_review", "Распознанный итог неизвестен; значение не восстановлено догадкой",
                      evidence_refs=[totals_source] if totals_source else [])
    observed = len(rows)
    status = "passed" if observed == reported_total else "failed"
    return _check("certificate_total", status, "Сверено число строк сюжетов; повторы не считаются отдельными сюжетами",
                  expected={"value": reported_total, "unit": "stories"},
                  observed={"value": observed, "unit": "stories"},
                  evidence_refs=[totals_source] if totals_source else [])


def check_air_date(raw_date: str | None, *, period_start: date | None, period_end: date | None,
                   row_id: str | None = None) -> dict[str, Any]:
    if not raw_date:
        return _check("air_date_period", "needs_review", "Дата основного эфира не распознана", object_ids=[row_id] if row_id else [])
    try:
        parsed = date.fromisoformat(raw_date) if "-" in raw_date else date.fromisoformat(
            f"{raw_date[6:10]}-{raw_date[3:5]}-{raw_date[0:2]}")
    except (ValueError, IndexError):
        return _check("air_date_period", "needs_review", "Дата имеет сомнительный формат OCR и не исправлялась автоматически",
                      object_ids=[row_id] if row_id else [], observed={"raw": raw_date})
    if period_start is None or period_end is None:
        return _check("air_date_period", "not_run", "Отчётный период не установлен", observed={"value": parsed.isoformat()})
    status = "passed" if period_start <= parsed <= period_end else "failed"
    return _check("air_date_period", status, "Дата сверена с отчётным периодом",
                  expected={"start": period_start.isoformat(), "end": period_end.isoformat()},
                  observed={"value": parsed.isoformat()}, object_ids=[row_id] if row_id else [])


def check_quantity(check_id: str, *, actual: float | None, expected: float | None,
                   operator: str = 'min', unit: str, source: dict | None = None,
                   complete: bool = True, object_ids: list[str] | None = None) -> dict:
    import math
    if operator not in {'min', 'exact', 'max'}:
        raise ValueError('Unknown operator')
    fields = dict(expected={'operator': operator, 'value': expected, 'unit': unit},
                  observed={'value': actual, 'unit': unit}, object_ids=object_ids or [],
                  evidence_refs=[source] if source else [])
    if expected is None:
        return _check(check_id, 'not_run', 'Требование не установлено', **fields)
    if actual is None or not complete:
        return _check(check_id, 'needs_review', 'Недостаточно данных для проверки всего периода', **fields)
    if not math.isfinite(actual) or not math.isfinite(expected) or actual < 0 or expected < 0:
        return _check(check_id, 'error', 'Некорректное числовое значение', **fields)
    passed = actual >= expected if operator == 'min' else actual <= expected if operator == 'max' else actual == expected
    return _check(check_id, 'passed' if passed else 'failed', 'Проверено явное количественное условие', **fields)


def check_package(*, project: dict, certificate: dict, media: list[dict], matches: list[dict],
                  year: int, month: int, complete_upload: bool = False,
                  tolerance_seconds: float = 0.0) -> list[dict]:
    """Check confirmed originals only; no fabricated media records for missing rows."""
    from calendar import monthrange
    from .regulation import RegulationChecker
    from ..documents.project import format_name
    period_start, period_end = date(year, month, 1), date(year, month, monthrange(year, month)[1])
    rows = certificate.get('rows', [])
    by_row = {str(r['row_id']): r for r in rows}
    by_file = {m['file_id']: m for m in media}
    confirmed = [m for m in matches if m.get('confirmed') and m.get('row_id') is not None]
    seen_rows, seen_files, original_media = set(), set(), []
    results = []
    for match in confirmed:
        rid, fid = str(match['row_id']), match['file_id']
        if rid in seen_rows or fid in seen_files:
            results.append(_check('duplicate_binding', 'needs_review', 'Повторная привязка требует подтверждения', object_ids=[fid, rid]))
            continue
        seen_rows.add(rid); seen_files.add(fid)
        row, item = by_row.get(rid), by_file.get(fid)
        if row is None or item is None:
            results.append(_check('binding_input', 'error', 'Привязка ссылается на отсутствующий объект', object_ids=[fid, rid])); continue
        if item.get('status') not in ('success', 'completed') or item.get('duration_seconds') is None:
            results.append(_check('media_processing', 'error', 'Материал не обработан полностью', object_ids=[fid])); continue
        original_media.append((row, item))
        fmt = format_name(row.get('format') or '')
        rule = project.get('formats', {}).get(fmt)
        checks = check_duration(file_id=fid, row_id=rid, actual_seconds=item.get('duration_seconds'),
                                declared_seconds=row.get('duration_seconds'),
                                minimum_seconds=rule.get('minimum_duration_seconds') if rule else None,
                                tolerance_seconds=tolerance_seconds)
        for c in checks:
            c['evidence_refs'] = [row['source']] if row.get('source') else []
            if rule and rule.get('source'): c['evidence_refs'].append(rule['source'])
        results.extend(checks)
    complete = (complete_upload and len(original_media) == len(media) == len(rows)
                and len(seen_files) == len(media))
    project_period = project.get('period') or {}
    applicable = True
    try:
        start = date.fromisoformat(project_period['start'])
        end = date.fromisoformat(project_period['end'])
        applicable = period_end >= start and period_start <= end
    except (KeyError, ValueError, TypeError):
        pass
    # Unknown bindings and missing media block period-wide conclusions.
    plan = next((p for p in project.get('monthly_plan', []) if p.get('month') == month), None)
    if not applicable:
        results.append(_check('monthly_quota', 'not_run', 'Выбранный месяц вне периода проекта',
                              evidence_refs=[project_period.get('source', {})]))
    elif plan:
        for quota in plan.get('quotas', []):
            fmt = quota.get('format', '')
            selected = original_media if 'Общее' in fmt else [(r, m) for r, m in original_media if format_name(r.get('format') or '') == fmt]
            results.append(check_quantity('monthly_quota', actual=len(selected), expected=quota.get('value'),
                            operator=quota.get('operator', 'min'), unit='stories', source=quota.get('source'), complete=complete))
    else:
        results.append(_check('monthly_quota', 'not_run', 'Нет плана для выбранного месяца'))
    for row in rows:
        results.append(check_air_date(row.get('main_air_date'), period_start=period_start, period_end=period_end, row_id=row.get('row_id')))
        for repeat in row.get('repeats', []):
            results.append(check_air_date(repeat.get('date'), period_start=period_start, period_end=period_end, row_id=row.get('row_id')))
    for total in project.get('totals', []):
        # Annual/project totals never become monthly requirements.
        if total.get('scope') != 'month' or total.get('month') != month:
            results.append(_check('project_total_applicability', 'not_run', 'План всего проекта не применяется к отдельному месяцу', evidence_refs=[total.get('source', {})])); continue
        for key, actual, unit in [('material_count', len(original_media), 'stories'),
                                  ('duration_seconds', sum(m['duration_seconds'] for _, m in original_media), 'seconds')]:
            if key in total:
                results.append(check_quantity('monthly_' + key, actual=actual, expected=total[key], unit=unit,
                                operator=total.get('operator', 'min'), source=total.get('source'), complete=complete))
    reported = certificate.get('reported_total')
    if reported is not None:
        results.append(check_certificate_totals(rows, reported))
    declared_duration = certificate.get('reported_duration_seconds')
    if declared_duration is not None:
        known_durations = [r.get('duration_seconds') for r in rows]
        results.append(check_quantity('certificate_duration_total', actual=sum(x for x in known_durations if x is not None),
                         expected=declared_duration, operator='exact', unit='seconds',
                         complete=all(x is not None for x in known_durations), source=certificate.get('totals_source')))
    if certificate.get('reported_repeats') is not None:
        results.append(check_quantity('certificate_repeat_total', actual=sum(len(r.get('repeats', [])) for r in rows),
                         expected=certificate['reported_repeats'], operator='exact', unit='broadcasts',
                         source=certificate.get('totals_source')))
    seen_numbers = set()
    for row in rows:
        number = row.get('row_number')
        if number in seen_numbers:
            results.append(_check('duplicate_row_number', 'needs_review', 'Повторяется номер строки', object_ids=[row.get('row_id')]))
        if number is not None: seen_numbers.add(number)
    results.append(RegulationChecker().check())
    return results
