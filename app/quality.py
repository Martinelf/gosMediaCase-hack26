import re

def russian_prose(text: str) -> bool:
    # URLs and product codes must not outweigh the language of the actual explanation.
    text = re.sub(r'https?://\S+|`[^`]*`', '', text)
    letters = [char for char in text if char.isalpha()]
    cyrillic = sum('\u0400' <= char <= '\u04ff' for char in letters)
    return bool(letters) and cyrillic >= min(4, len(letters)) and cyrillic / len(letters) >= .2
