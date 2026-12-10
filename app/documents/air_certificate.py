"""Conservative extraction of air-certificate rows and source coordinates."""

from __future__ import annotations

import re
from typing import Any

from .project import month_number, format_name, _meta, _source, _tables


def parse_duration(raw: str) -> int | None:
    value = raw.strip().replace(",", ".")
    # In the certificate's chronometry column, 1.10 is 1 min 10 sec.
    m = re.fullmatch(r"(\d{1,3})[.:](\d{1,2})", value)
    if m:
        seconds = int(m.group(2))
        return int(m.group(1)) * 60 + seconds if seconds < 60 else None
    m = re.search(r"(\d+)\s*[:.]\s*(\d{1,2})", value)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:сек|с)\b", value, re.I)
    if m:
        return round(float(m.group(1).replace(",", ".")))
    m = re.search(r"(\d+)\s*(?:мин|м)\s*(?:(\d+)\s*(?:сек|с))?", value, re.I)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2) or 0)
    return None


def _month(text: str) -> int | None:
    return month_number(text)


def _broadcasts(dates: str | None, times: str | None, source: dict) -> tuple[str | None, str | None, list[dict]]:
    raw_dates = [line.strip() for line in (dates or '').splitlines() if line.strip()]
    time_lines = [line.strip() for line in (times or '').splitlines() if line.strip()]
    def valid_time(value: str) -> str | None:
        if not re.fullmatch(r'\d{1,2}:\d{2}', value): return None
        hour, minute = map(int, value.split(':'))
        return value if hour < 24 and minute < 60 else None
    main_time = valid_time(time_lines[0]) if time_lines else None
    raw_times = [valid_time(line) for line in time_lines[1:]]
    main_raw = raw_dates[0] if raw_dates and not raw_dates[0].lower().startswith('повтор') else None
    main = main_raw if main_raw and re.fullmatch(r'\d{2}\.\d{2}\.\d{4}', main_raw) else None
    repeat_dates = [s for s in raw_dates[1:] if re.fullmatch(r'\d{2}\.\d{2}\.\d{4}', s)]
    repeated = []
    for time in raw_times:
        if time is None: continue
        repeated.append({'date':repeat_dates[0] if len(repeat_dates) == 1 else None,
                         'time':time, 'raw': dates or '', 'source':source})
    return main, main_time, repeated


def parse_air_certificate(document: Any) -> dict[str, Any]:
    tables = _tables(document)
    certificate = {"document_id": _meta(document, "document_id"), "month": None,
                   "project": None, "agreement": None, "rows": [], "totals": [], "warnings": []}
    from pathlib import PurePosixPath
    relative_path = _meta(document, 'relative_path').replace('\\', '/')
    source_folder = str(PurePosixPath(relative_path).parent) if relative_path else ''
    certificate['source_folder'] = source_folder
    raw_text = (document.get("text", "") if isinstance(document, dict) else getattr(document, "text", "")) or ""
    certificate["month"] = _month(raw_text)
    for field, pattern in [('project', r'(?:наименование проекта|проект)\s*[:№]\s*([^\n]+)'),
                           ('agreement', r'соглашени[ея]\s*№\s*([^\s,;]+)')]:
        match = re.search(pattern, raw_text, re.I)
        if match and re.search(r'[\w\d]', match[1]) and not re.fullmatch(r'[_ХXхx\s]+', match[1]):
            certificate[field] = match[1].strip()
    for match in re.finditer(r"(?:за|в)\s+([А-Яа-яЁё]+)\s+(20\d{2})", raw_text):
        month = _month(match.group(1))
        if month:
            certificate["month"] = month
            certificate["year"] = int(match.group(2))
            break
    for table_index, table in enumerate(tables):
        rows = table.get("rows", [])
        if not rows:
            continue
        header_idx = next((i for i, row in enumerate(rows[:4])
                           if sum(bool(re.search(r"(?:№|тема|назван|формат|хронометраж|дата|время|повтор)",
                                                 str(cell or ""), re.I)) for cell in row) >= 2), 0)
        headers = [str(x or "").strip().lower() for x in rows[header_idx]]
        def find_col(patterns: tuple[str, ...]) -> int | None:
            return next((i for i, h in enumerate(headers) if any(re.search(p, h, re.I) for p in patterns)), None)
        cols = {"number": find_col((r"№", r"номер", r"п/п")),
                "theme": find_col((r"тема", r"название", r"наименован", r"сюжет")),
                "format": find_col((r"формат", r"вид")),
                "duration": find_col((r"хронометраж", r"длительност")),
                "date": find_col((r"дата",)), "time": find_col((r"время",)),
                "repeat": find_col((r"повтор",))}
        data_seen = False
        for row_idx in range(header_idx + 1, len(rows)):
            cells = [str(c or "").strip() for c in rows[row_idx]]
            if not any(cells):
                continue
            if re.search(r"итого|всего", " | ".join(cells), re.I):
                continue
            first_data_row = not data_seen
            data_seen = True
            num = None
            if cols["number"] is not None and cols["number"] < len(cells):
                m = re.fullmatch(r"\s*(\d{1,3})\s*[.)]?\s*", cells[cols["number"]])
                num = int(m.group(1)) if m else None
            if num is None:
                # Numeric first cell is accepted only when the table header indicates a row number.
                first = re.fullmatch(r"\s*(\d{1,3})\s*[.)]?\s*", cells[0]) if cells else None
                if first and (cols["number"] == 0 or re.search(r"№|п/п|номер", " ".join(headers), re.I)):
                    num = int(first.group(1))
            def cell(key: str) -> str | None:
                index = cols[key]
                return cells[index] if index is not None and index < len(cells) and cells[index] else None
            duration_raw = cell("duration")
            date_raw, time_raw = cell("date"), cell("time")
            theme, fmt = cell("theme"), cell("format")
            if not fmt and theme:
                candidate = format_name(theme)
                fmt = candidate if candidate != theme.strip() else None
            repeat = cell("repeat")
            if num is None and (not certificate['rows'] or certificate['rows'][-1].get('page') == table.get('page',1)):
                joined = ' | '.join(cells)
                dates = re.findall(r'\b\d{2}\.\d{2}\.\d{4}\b',joined)
                times = re.findall(r'\b\d{1,2}:\d{2}\b',joined)
                if certificate['rows'] and re.search(r'повтор',joined,re.I) and times:
                    previous=certificate['rows'][-1]
                    for time_value in times:
                        previous['repeats'].append({'date':dates[0] if len(dates)==1 else None,
                            'time':time_value,'raw':joined,'source':_source(document,int(table.get('page',1)),joined,row=row_idx+1)})
                elif joined.strip(' |'):
                    certificate.setdefault('unassigned_fragments',[]).append({'raw_cells':cells,
                        'source':_source(document,int(table.get('page',1)),joined,row=row_idx+1)})
                    certificate['requires_review']=True
                continue
            if num is None and certificate["rows"] and not any([theme, fmt, duration_raw, date_raw, time_raw]):
                previous = certificate["rows"][-1]
                if previous.get("page") != table.get("page", 1):
                    previous["continuation"] += "\n" + " | ".join(cells)
                continue
            if num is None and certificate["rows"] and certificate["rows"][-1].get("page") != table.get("page", 1) and first_data_row:
                # First unnumbered row on a new page is commonly a wrapped continuation.
                previous = certificate["rows"][-1]
                for key, value in (("theme", theme), ("format", fmt)):
                    if value:
                        previous[key] = (previous.get(key) or "") + "\n" + value
                if duration_raw:
                    previous["continuation"] += "\n" + duration_raw
                if date_raw or time_raw or repeat:
                    # Preserve the source text without guessing which repeat field it belongs to.
                    previous["continuation"] += "\n" + " | ".join(cells)
                    previous['date_raw'] = (previous.get('date_raw') or '') + '\n' + (date_raw or '')
                    previous['time_raw'] = (previous.get('time_raw') or '') + '\n' + (time_raw or '')
                    main_date, main_time, broadcasts = _broadcasts(previous['date_raw'], previous['time_raw'],
                        _source(document, int(table.get('page', 1)), ' | '.join(cells), row=row_idx + 1))
                    previous.update(main_air_date=main_date, main_air_time=main_time, repeats=broadcasts)
                previous.setdefault("continuation_sources", []).append(
                    _source(document, int(table.get("page", 1)), " | ".join(cells), row=row_idx + 1))
                continue
            if num is None:
                certificate.setdefault('unassigned_fragments', []).append({'raw_cells': cells,
                    'source': _source(document,int(table.get('page',1)),' | '.join(cells),row=row_idx+1)})
                certificate['requires_review'] = True
                continue
            if num is None and not any([theme, fmt, duration_raw, date_raw, time_raw]):
                continue
            result = {"row_id": f"{_meta(document, 'document_id')}:page:{table.get('page', 1)}:table:{table_index}:row:{row_idx + 1}",
                      "document_id": _meta(document, 'document_id'), 'source_folder': source_folder,
                      "row_number": num, "theme": theme, "format": format_name(fmt) if fmt else None,
                      "duration_seconds": parse_duration(duration_raw) if duration_raw else None,
                      "duration_raw": duration_raw, "main_air_date": date_raw,
                      "main_air_time": time_raw, "repeats": [], "page": table.get("page", 1),
                      "row": row_idx + 1, "raw_cells": cells, "continuation": ""}
            result.update(date_raw=date_raw, time_raw=time_raw)
            if date_raw and ('\n' in date_raw or time_raw and '\n' in time_raw):
                main_date, main_time, broadcasts = _broadcasts(date_raw, time_raw,
                    _source(document, int(result['page']), ' | '.join(cells), row=row_idx + 1))
                result.update(main_air_date=main_date, main_air_time=main_time, repeats=broadcasts)
            if table.get('needs_review'):
                result['needs_review'] = True
                result.setdefault('warnings', []).append('Существующий текстовый слой требует сверки с изображением')
            if repeat:
                result["repeats"] = [{"raw": part.strip(), "date": None, "time": None}
                                     for part in re.split(r"\n|;|,(?=\s*\d)", repeat) if part.strip()]
                for broadcast in result['repeats']:
                    dm = re.search(r'\b\d{2}\.\d{2}\.\d{4}\b', broadcast['raw'])
                    tm = re.search(r'\b\d{1,2}:\d{2}\b', broadcast['raw'])
                    broadcast.update(date=dm[0] if dm else None, time=tm[0] if tm else None,
                                     source=_source(document, int(result['page']), broadcast['raw'], row=row_idx + 1))
            result["source"] = _source(document, int(result["page"]), " | ".join(cells), row=row_idx + 1)
            if result["duration_seconds"] is None and duration_raw:
                result["warnings"] = ["Хронометраж не удалось однозначно разобрать"]
            certificate["rows"].append(result)
        # Keep explicit totals verbatim, but never reinterpret OCR glyphs as numbers.
        for row_idx, row in enumerate(rows):
            joined = " | ".join(str(c or "") for c in row)
            if re.search(r"итого|всего", joined, re.I):
                certificate["totals"].append({"raw_cells": row, "source": _source(
                    document, int(table.get("page", 1)), joined, row=row_idx + 1)})
    if not certificate["rows"]:
        certificate["warnings"].append("Строки эфирной справки не удалось уверенно извлечь из таблиц")
    if any(t.get('needs_review') for t in tables):
        certificate['requires_review'] = True
        certificate['warnings'].append('Разбор по существующему текстовому слою: подтвердите сомнительные значения по страницам')
    return certificate
