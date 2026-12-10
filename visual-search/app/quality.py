"""Conservative language gate for generated prose, not an accuracy or identity detector."""
import re

from .models import DraftAnswer, Observation


def russian_prose(text: str) -> bool:
    # URLs and product codes must not outweigh the language of the actual explanation.
    text = re.sub(r'https?://\S+|`[^`]*`', '', text)
    letters = [char for char in text if char.isalpha()]
    cyrillic = sum('\u0400' <= char <= '\u04ff' for char in letters)
    return bool(letters) and cyrillic >= min(4, len(letters)) and cyrillic / len(letters) >= .2


def invalid_language_fields(value: Observation | DraftAnswer) -> list[str]:
    fields = ['description', 'confidence_reason']
    if isinstance(value, DraftAnswer):
        fields.append('short_description')
    invalid = []
    for name in fields:
        text = getattr(value, name)
        if not text and name == 'confidence_reason' and isinstance(value, Observation):
            continue  # The visual fallback supplies its own Russian explanation.
        if not russian_prose(text):
            invalid.append(name)
    return invalid
