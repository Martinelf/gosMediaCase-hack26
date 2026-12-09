"""Source-grounded extraction. Unknown/conflicting values stay unknown."""
from collections import defaultdict
from decimal import Decimal
import json
import re
from typing import Literal
from pydantic import Field, ValidationError
from .reader import ReadDocument, normalize
from ..schemas.contract import ContractModel, Criteria, DocumentRequest, ExtractResponse, Reference
from ..utils.files import ProcessingError

FactName = Literal['region', 'year', 'material_count', 'total_duration_sec', 'min_duration_by_type',
                   'topics', 'monthly_schedule', 'subsidy_amount', 'deadline', 'reporting_requirements', 'format_counts']


class Fact(ContractModel):
    field: FactName
    value: str
    reference: Reference


class FactSet(ContractModel):
    facts: list[Fact] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class Details(ContractModel):
    region: str | None = None
    year: int | None = Field(default=None, ge=2000, le=2100)
    material_count: int | None = Field(default=None, ge=0)
    total_duration_sec: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    min_duration_by_type: dict[Literal['extended', 'news', 'thematic', 'other'], float] = Field(default_factory=dict)
    topics: list[str] = Field(default_factory=list)
    monthly_schedule: dict[str, dict[str, int | None]] = Field(default_factory=dict)
    subsidy_amount: str | None = None
    deadline: str | None = None
    reporting_requirements: list[str] = Field(default_factory=list)
    format_counts: dict[str, int] = Field(default_factory=dict)


class DetailedExtract(ContractModel):
    contract_version: Literal['1.0'] = '1.0'
    criteria: Details
    facts: list[Fact]
    warnings: list[str]


FORMATS = {'extended': r'расширенн', 'news': r'информационн', 'thematic': r'рубри[кч]|интервью'}
MONTHS = ['январь', 'февраль', 'март', 'апрель', 'май', 'июнь', 'июль', 'август', 'сентябрь', 'октябрь', 'ноябрь', 'декабрь']
DURATION = re.compile(r'(\d+)\s*(?:минут\w*|мин\.?)(?:\s*(\d+)\s*(?:секунд\w*|сек\.?))?', re.I)
TOPICS = {'Экономика': r'экономик', 'Социальная сфера': r'социальн\w* сфер',
          'Инфраструктура': r'инфраструктур', 'Инвестиции': r'инвестиционн',
          'Инновации': r'инновационн', 'Демография': r'демограф',
          'Государственные программы': r'государственн\w* программ',
          'Национальные проекты': r'национальн\w* проект', 'Образование': r'образовани',
          'Здравоохранение': r'здравоохранени', 'Культура': r'культур', 'Спорт': r'спорт',
          'Экология': r'экологи', 'ЖКХ': r'\bжкх\b', 'Транспорт': r'транспорт'}


def reference(doc, block) -> Reference:
    return Reference(document=doc.document, locator=block.locator, quote=block.text)


def local_facts(documents: list[ReadDocument]) -> list[Fact]:
    facts = []
    for doc in documents:
        if doc.kind not in {'project', 'agreement', 'regulation'}:
            continue
        for block in doc.blocks:
            text = block.text
            lower = text.lower()
            ref = reference(doc, block)
            def add(name, value):
                facts.append(Fact(field=name, value=json.dumps(value, ensure_ascii=False), reference=ref))
            if re.search(r'красноярск(?:ий|ого|ому|ом)\s+кра[йяею]', lower):
                add('region', 'Красноярский край')
            # Do not mistake regulation dates or dates in appendices for the project year.
            if doc.kind in {'project', 'agreement'} and re.search(r'период|реализаци|график|предоставлени.*в\s+20\d\d\s+году', lower):
                years = set(re.findall(r'\b20\d{2}\b', text))
                if len(years) == 1:
                    add('year', int(next(iter(years))))
            if doc.kind != 'regulation':
                # Normalize only topics explicitly listed in project goals/content.
                if doc.kind == 'project' and re.search(r'освещение вопросов|цели проекта|компетенции населения|информирование граждан', lower):
                    topics = [name for name, pattern in TOPICS.items() if re.search(pattern, lower)]
                    if topics:
                        add('topics', topics)
                count = re.search(r'(?:общее количество материалов\D{0,80}|объем оригинальных материалов.{0,100}?общее количество материалов\s*)(?:не менее\s*)?(\d+)', lower)
                if count:
                    add('material_count', int(count[1]))
                if re.search(r'общ(?:ее|ий)\s+(?:количество|объем).*материал', lower):
                    duration = re.search(r'общим хронометражем\s+не менее\s+' + DURATION.pattern, lower)
                    if duration:
                        add('total_duration_sec', int(duration[1]) * 60 + int(duration[2] or 0))
                # Only per-material minima. Aggregate format runtimes must not become per-file rules.
                if 'не менее' in lower and not re.search(r'общим хронометражем|общий хронометраж', lower):
                    for kind, pattern in FORMATS.items():
                        if re.search(pattern, lower):
                            minima = re.findall(r'не менее\s+' + DURATION.pattern, lower)
                            if len(minima) == 1 and sum(bool(re.search(p, lower)) for p in FORMATS.values()) == 1:
                                add('min_duration_by_type', {kind: int(minima[0][0]) * 60 + int(minima[0][1] or 0)})
                money = re.search(r'субсиди[яи].{0,150}?(?:общем размере|в размере)\s+([\d\s\u00a0]+)(?:\s*\([^)]*\))?\s*руб', lower)
                if money:
                    add('subsidy_amount', re.sub(r'\s', '', money[1]))
                if 'не позднее' in lower and 'реализац' in lower:
                    add('deadline', text)
                end = re.search(r'\bпо\s+(\d{1,2})\s+декабря\s+(20\d{2})\s+года', lower)
                if end and 'график выхода' in lower:
                    add('deadline', f'{end[2]}-12-{int(end[1]):02}')
                if re.search(r'представл|предоставл', lower) and re.search(r'отчет|отчёт', lower):
                    add('reporting_requirements', [text])
            for kind, pattern in FORMATS.items():
                if re.search(pattern, lower):
                    match = re.search(r'(\d+)\s+(?:расширенных|информационных|рубрик)', lower)
                    if match and len([p for p in FORMATS.values() if re.search(p, lower)]) == 1:
                        add('format_counts', {kind: int(match[1])})
        if doc.kind == 'project':
            for number, table in enumerate(doc.tables, 1):
                heading = ' '.join(' '.join(r) for r in table[:2]).lower()
                if all(x in heading for x in ('месяц', 'расширенн', 'информационн')):
                    for row_number, row in enumerate(table, 1):
                        if len(row) >= 5 and row[0].lower().strip() in MONTHS:
                            month = str(MONTHS.index(row[0].lower().strip()) + 1)
                            values = [int(x) if x.isdigit() else None for x in row[1:5]]
                            value = {month: dict(zip(('extended', 'news', 'thematic', 'total'), values))}
                            facts.append(Fact(field='monthly_schedule', value=json.dumps(value), reference=Reference(
                                document=doc.document, locator=f'таблица {number}, строка {row_number}', quote=' | '.join(row))))
    return facts


def source_grounded(fact: Fact, documents: list[ReadDocument]) -> bool:
    return bool(fact.reference.locator) and any(d.document == fact.reference.document and
        d.contains(fact.reference.quote, fact.reference.locator) for d in documents)


def numeric_grounded(fact: Fact, value) -> bool:
    """Reject hallucinated numerals even inside otherwise real source quotes."""
    if fact.field not in {'year', 'material_count', 'total_duration_sec', 'min_duration_by_type', 'subsidy_amount', 'format_counts', 'monthly_schedule'}:
        return True
    quote = normalize(fact.reference.quote).replace(',', '.')
    raw_numbers = {Decimal(n) for n in re.findall(r'\d+(?:\.\d+)?', quote)}
    compact = re.sub(r'(?<=\d)\s+(?=\d)', '', quote)
    raw_numbers |= {Decimal(n) for n in re.findall(r'\d+(?:\.\d+)?', compact)}
    durations = {Decimal(int(m[1]) * 60 + int(m[2] or 0)) for m in DURATION.finditer(quote)}
    def leaves(v):
        if isinstance(v, dict):
            return [n for x in v.values() for n in leaves(x)]
        return [v] if v is not None else []
    try:
        valid = raw_numbers | durations if fact.field in {'total_duration_sec', 'min_duration_by_type'} else raw_numbers
        return all(Decimal(str(x)) in valid for x in leaves(value))
    except Exception:
        return False


def combine(facts: list[Fact], request: DocumentRequest, documents: list[ReadDocument], warnings: list[str]) -> DetailedExtract:
    candidates = defaultdict(list)
    accepted = []
    for fact in facts:
        if not source_grounded(fact, documents):
            warnings.append(f'{fact.field}: отклонена неподтверждённая цитата.')
            continue
        try:
            value = json.loads(fact.value)
        except ValueError:
            value = fact.value
        try:
            # Validate each extracted field independently, including numeric ranges.
            checked = Details.model_validate({fact.field: value}).model_dump()[fact.field]
            if not numeric_grounded(fact, checked):
                raise ValueError('numeric provenance')
            if fact.field == 'min_duration_by_type' and any(v < 0 for v in checked.values()):
                raise ValueError('negative duration')
            candidates[fact.field].append(checked)
            accepted.append(fact)
        except (ValidationError, ValueError, TypeError):
            warnings.append(f'{fact.field}: значение не подтверждено источником или не соответствует схеме.')
    # These supplied examples refer to different media; never merge their obligations.
    domains = set()
    for doc in documents:
        if doc.kind in {'agreement', 'project'}:
            text = doc.text.lower()
            if re.search(r'тираж газеты|полос формата|печатного сми', text):
                domains.add('print')
            if re.search(r'расширенных видеоматериалов|телевизионных проектов', text):
                domains.add('tv')
    if len(domains) > 1:
        warnings.append('КОНФЛИКТ ПРОЕКТОВ: газетное соглашение и ТВ-проект. Загрузите документы одного проекта; критерии не объединены.')
        return DetailedExtract(criteria=Details(), facts=accepted, warnings=list(dict.fromkeys(warnings)))
    values = {}
    for name, options in candidates.items():
        if name in {'min_duration_by_type', 'format_counts', 'monthly_schedule'}:
            merged = {}
            for option in options:
                for key, value in option.items():
                    if key in merged and merged[key] != value:
                        merged[key] = None
                        warnings.append(f'Конфликт {name}.{key}; требуется уточнить источник.')
                    elif key not in merged:
                        merged[key] = value
            values[name] = {k: v for k, v in merged.items() if v is not None}
        elif name in {'topics', 'reporting_requirements'}:
            values[name] = list(dict.fromkeys(x for option in options for x in option))
        else:
            unique = {json.dumps(o, sort_keys=True, ensure_ascii=False) for o in options}
            if len(unique) == 1:
                values[name] = options[0]
            else:
                warnings.append(f'Конфликт {name}; значение оставлено неизвестным.')
    details = Details.model_validate(values)
    if any(v is None for month in details.monthly_schedule.values() for v in month.values()):
        warnings.append('Помесячный график содержит нечитаемые/неизвестные значения; они оставлены null и не восстановлены догадкой.')
    for field in ('region', 'year', 'material_count', 'total_duration_sec'):
        if getattr(details, field) is None:
            warnings.append(f'{field}: значение не найдено/не подтверждено.')
    if not details.min_duration_by_type:
        warnings.append('Минимальные длительности по форматам не найдены; укажите их вручную.')
    if not details.topics:
        warnings.append('Темы не извлечены; требуется указать их вручную.')
    return DetailedExtract(criteria=details, facts=accepted, warnings=list(dict.fromkeys(warnings)))


def extract_details(request: DocumentRequest, documents: list[ReadDocument], client, warnings: list[str]) -> DetailedExtract:
    facts = local_facts(documents)
    if client.available:
        for doc in documents:
            if doc.kind not in {'project', 'agreement', 'regulation'} or not doc.blocks:
                continue
            # Chunk by whole blocks; no silent truncation and stable locators.
            chunks, batch, size = [], [], 0
            for block in doc.blocks:
                if batch and size + len(block.text) > 20_000:
                    chunks.append(batch)
                    batch, size = [], 0
                batch.append({'locator': block.locator, 'text': block.text})
                size += len(block.text)
            if batch:
                chunks.append(batch)
            for chunk in chunks:
                try:
                    response = client.generate('criteria', {'project': request.project, 'document': doc.document,
                        'kind': doc.kind, 'blocks': chunk}, FactSet)
                    facts.extend(response.facts)
                    warnings.extend(response.warnings)
                except ProcessingError as exc:
                    warnings.append(str(exc))
    else:
        warnings.append('GigaChat недоступен/отключён: извлечены только явно распознанные локальные показатели. Подтвердите критерии вручную.')
    return combine(facts, request, documents, warnings)


def contract_response(details: DetailedExtract, request: DocumentRequest) -> ExtractResponse:
    refs = {f.reference.model_dump_json(): f.reference for f in details.facts}
    warnings = list(details.warnings)
    if details.criteria.year is None:
        warnings.append('Контракт 1.0 требует year: использован год из запроса, он НЕ подтверждён документами. Все прочие неизвестные числа остаются null.')
    return ExtractResponse(criteria=Criteria(region=details.criteria.region or '', year=details.criteria.year or request.year,
        material_count=details.criteria.material_count, total_duration_sec=details.criteria.total_duration_sec,
        min_duration_by_type=details.criteria.min_duration_by_type, topics=details.criteria.topics,
        references=list(refs.values())), warnings=warnings)
