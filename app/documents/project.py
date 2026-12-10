"""Conservative extraction of project criteria with source citations."""

from __future__ import annotations

import re
from typing import Any

MONTHS = {"январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5,
          "июн": 6, "июл": 7, "август": 8, "сентябр": 9, "октябр": 10,
          "ноябр": 11, "декабр": 12}


def month_number(text: str) -> int | None:
    return next((n for stem, n in MONTHS.items() if re.search(r"(?<!\w)" + stem + r"[а-яё]*(?!\w)", text, re.I)), None)


def format_name(text: str) -> str:
    for stem, label in (("расширенн", "Расширенные видеоматериалы"),
                        ("информационн", "Информационные видеоматериалы"),
                        ("рубрик", "Рубрики программы")):
        if stem in text.lower():
            return label
    return text.strip()


def _pages(document: Any) -> list[dict[str, Any]]:
    if isinstance(document, dict):
        return document.get("pages", []) or [{"page": 1, "text": document.get("text", "")}]
    return getattr(document, "pages", []) or [{"page": 1, "text": getattr(document, "text", "")}]


def _tables(document: Any) -> list[dict[str, Any]]:
    return document.get("tables", []) if isinstance(document, dict) else getattr(document, "tables", [])


def _meta(document: Any, name: str) -> str:
    value = document.get(name) if isinstance(document, dict) else getattr(document, name, "")
    return str(value or "")


def _source(document: Any, page: int, quote: str, *, row: int | None = None,
            cell: int | None = None) -> dict[str, Any]:
    result = {"document_id": _meta(document, "document_id"), "document": _meta(document, "name"),
              "page": page, "quote": quote}
    if _meta(document, 'mime_type') != 'application/pdf':
        result['logical_page'] = page
        result['page'] = None
    if row is not None:
        result["row"] = row
    if cell is not None:
        result["cell"] = cell
    return result


def _duration_seconds(raw: str) -> float | None:
    value = raw.strip().replace(",", ".")
    # In a chronometry column, 1.10 means 1 minute 10 seconds.
    m = re.fullmatch(r"(\d{1,3})[.:](\d{1,2})", value)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    m = re.search(r"(\d+)\s*мин\w*\s*(?:(\d+)\s*сек\w*)?", value, re.I)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2) or 0)
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:секунд|сек\b|с\b)", value, re.I)
    if m:
        return float(m.group(1).replace(",", "."))
    m = re.search(r"(\d+)\s*(?:минут|мин\b)\s*(?:(\d+)\s*(?:секунд|сек\b|с\b))?", value, re.I)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2) or 0)
    return None


def extract_project_criteria(document: Any) -> dict[str, Any]:
    """Extract explicit values only. Unmatched or ambiguous values remain unknown."""
    pages = _pages(document)
    text = "\n".join(str(p.get("text", "")) for p in pages)
    criteria: list[dict[str, Any]] = []
    formats: dict[str, dict[str, Any]] = {}
    # Capture explicit named format/minimum pairs from prose without assuming project-specific names.
    for i, line in enumerate(text.splitlines()):
        if not re.search(r"\b(?:минимальн|не менее|продолжительност|хронометраж)\w*", line, re.I):
            continue
        if re.search(r"общим хронометражем|общее количество", line, re.I):
            continue
        duration_matches = list(re.finditer(r"\b\d+\s*мин\w*(?:\s*\d+\s*сек\w*)?|\b\d+(?:[.,]\d+)?\s*сек\w*|\b\d{1,3}[:.]\d{1,2}\b", line, re.I))
        if not duration_matches:
            continue
        for match in duration_matches:
            raw = match.group(0)
            seconds = _duration_seconds(raw)
            if seconds is None:
                continue
            label = line[:match.start()].strip(" :—–-\t")[-100:]
            label = format_name(label)
            if not label:
                label = "Формат не определён"
            source_page = 1
            offset = sum(len(x) + 1 for x in text.splitlines()[:i])
            current = 0
            for p in pages:
                current += len(str(p.get("text", "")))
                if offset <= current:
                    source_page = int(p.get("page", 1)); break
                current += 1
            item = {"format": label, "operator": "min", "value": seconds, "unit": "seconds",
                    "raw_value": raw, "source": _source(document, source_page, line)}
            criteria.append(item)
            formats[label] = {"minimum_duration_seconds": seconds, "source": item["source"]}
    period = None
    period_match = re.search(r"(?:период|срок реализации)[^\n:]*[:—-]?\s*(\d{2}\.\d{2}\.\d{4})\s*[-–—по]+\s*(\d{2}\.\d{2}\.\d{4})", text, re.I)
    if period_match:
        period = {"start_raw": period_match.group(1), "end_raw": period_match.group(2),
                  "source": _source(document, 1, period_match.group(0))}
    if period is None:
        match = re.search(r'период\s+с\s+([а-яё]+)\s+(20\d{2})\s+года\s+по\s+(\d{1,2})\s+([а-яё]+)\s+(20\d{2})', text, re.I)
        if match and month_number(match[1]) and month_number(match[4]):
            period = {'start': f'{match[2]}-{month_number(match[1]):02d}-01',
                      'end': f'{match[5]}-{month_number(match[4]):02d}-{int(match[3]):02d}',
                      'source': _source(document, 1, match[0])}
    monthly_plan = []
    for table in _tables(document):
        for row_idx, row in enumerate(table.get("rows", [])):
            cells = [str(x or "").strip() for x in row]
            joined = " | ".join(cells)
            mn = month_number(cells[0]) if cells else None
            month = (mn, cells[0]) if mn else None
            if not month:
                continue
            numbers = [int(x) for x in cells[1:] if re.fullmatch(r"\d+", x)]
            if len(numbers) < 2:
                continue
            monthly_plan.append({"month": month[0], "month_label": cells[0], "raw_cells": cells,
                                 "values": numbers,
                                 "quotas": [{"format": format_name(str(header)), "operator": "min",
                                             "value": int(value), "unit": "stories",
                                             "source": _source(document, int(table.get("page", 1)), str(value), row=row_idx + 1, cell=ci + 1)}
                                            for ci, (header, value) in enumerate(zip(
                                                next((r for r in table.get("rows", []) if len(r) == len(cells) and any("Месяц" in str(c) for c in r)), []), cells))
                                            if ci > 0 and re.fullmatch(r"\d+", value)],
                                 "source": _source(document, int(table.get("page", 1)), joined,
                                                    row=row_idx + 1)})
    totals = []
    for line in text.splitlines():
        m = re.search(r"(?:общее количество.*?:\s*)(\d+)\s+материал\w*.*?не менее\s+(\d+\s*мин\w*(?:\s*\d+\s*сек\w*)?)", line, re.I)
        if m:
            totals.append({"scope": "project", "material_count": int(m.group(1)),
                           "duration_seconds": _duration_seconds(m.group(2)),
                           "operator": "min", "source": _source(document, 1, line)})
    themes, repeat_rules = [], []
    for p in pages:
        for li, line in enumerate(str(p.get("text", "")).splitlines(), 1):
            if re.search(r"тематик|тематическ.*направлен|номинаци|освещени", line, re.I):
                themes.append({"text": line, "source": {**_source(document, int(p.get("page", 1)), line), "line": li}})
            if re.search(r"повтор", line, re.I):
                repeat_rules.append({"text": line, "source": {**_source(document, int(p.get("page", 1)), line), "line": li}})
    return {"document_id": _meta(document, "document_id"), "criteria": criteria, "totals": totals,
            "themes": themes, "repeat_rules": repeat_rules,
            "formats": formats, "period": period, "monthly_plan": monthly_plan,
            "raw_text": text, "warnings": [] if criteria else ["Явные минимумы форматов не извлечены"]}
