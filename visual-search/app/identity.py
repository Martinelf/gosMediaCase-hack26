"""Names grounded in supplied/visible text, never in facial appearance."""
import json
import re
import unicodedata

from .models import PersonMention, PersonNameContext, Source


def normalized(text: str) -> str:
    return ' '.join(unicodedata.normalize('NFKC', text).casefold().replace('ё', 'е').split())


def grounded_person(mention: PersonMention, text: str) -> PersonNameContext | None:
    name, quote = mention.name.strip(), mention.quote.strip()
    # A model cannot introduce missing names or expand initials from its knowledge.
    words = name.split()
    if mention.ambiguous or mention.relation not in ('caption', 'nameplate') or not 2 <= len(words) <= 4:
        return None
    if not all(re.fullmatch(r"[^\W\d_][^\W\d_’'\-]*", word) for word in words):
        return None
    if not quote or normalized(quote) not in normalized(text):
        return None
    if not re.search(r'(?<!\w)' + re.escape(normalized(name)) + r'(?!\w)', normalized(quote)):
        return None
    return PersonNameContext(name=name, basis='visible_text', evidence_text=quote,
        explanation='Имя прочитано в подписи или табличке. Личность человека по лицу не подтверждалась.')


def source_support(context: PersonNameContext, sources: list[Source], searched: bool) -> None:
    pattern = r'(?<!\w)' + re.escape(normalized(context.name)) + r'(?!\w)'
    context.source_ids = [s.id for s in sources if s.kind == 'web' and
                          re.search(pattern, normalized(s.title + ' ' + s.snippet))]
    if context.source_ids:
        context.verification = 'name_mentioned_in_sources'
        context.explanation += ' Найденные источники упоминают это имя; связь источников с фотографией не установлена.'
    elif searched:
        context.verification = 'not_found'
        context.explanation += ' В полученных источниках точное имя не найдено.'
    else:
        context.explanation += ' Внешняя проверка имени не выполнена.'


def visible_text_from_response(text: str) -> str:
    """Recover only an explicit OCR field from malformed-schema JSON, never free prose."""
    try:
        value = json.loads(re.sub(r'^```(?:json)?\s*|\s*```$', '', text.strip()))
        if isinstance(value, dict) and len(value) == 1:
            key = next(iter(value))
            if key in ('result', 'data', 'observation', 'answer'):
                value = value[key]
        visible = value.get('visible_text') if isinstance(value, dict) else None
        return visible[:8000] if isinstance(visible, str) else ''
    except ValueError:
        return ''
