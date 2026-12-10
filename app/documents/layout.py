"""Read an explicitly headed air-certificate table from PDF word coordinates.

This is a fallback for a broken table grid/text layer. It does not repair OCR text.
Every cell retains the original words and coordinates for manual verification.
"""
from pathlib import Path
import re


def certificate_word_tables(path: str | Path) -> list[dict]:
    import pymupdf
    tables = []
    with pymupdf.open(path) as pdf:
        first = pdf[0].get_text('words')
        def heading(token):
            hits = [w for w in first if w[4].casefold() == token.casefold()]
            return max(hits, key=lambda w: w[1]) if hits else None
        heads = [heading(x) for x in ('Тема', 'Дата', 'Время', 'Хронометраж')]
        if any(h is None for h in heads):
            return []
        header_y = max(h[3] for h in heads)
        starts = [h[0] for h in heads]
        number_words = [w for w in first if w[1] > header_y and w[0] < starts[0] / 2 and re.fullmatch(r'\d{1,3}', w[4])]
        if not number_words:
            return []
        first_y = min(w[1] for w in number_words)
        theme_words = [w for w in first if abs(w[1] - first_y) < 6 and w[0] > number_words[0][2] and w[0] < starts[1]]
        if not theme_words:
            return []
        boundaries = [min(w[0] for w in theme_words) - 3, starts[1] - 20, starts[2] - 5, starts[3]]
        for pi, page in enumerate(pdf):
            words = page.get_text('words')
            marks = sorted([w for w in words if w[0] < boundaries[0] and re.fullmatch(r'\d{1,3}', w[4])
                            and (pi > 0 or w[1] > header_y)], key=lambda w: w[1])
            if not marks: continue
            end = min([w[1] for w in words if w[4].casefold() == 'общее'] or [page.rect.height])
            rows = [['№', 'Тема сюжета', 'Дата', 'Время', 'Хронометраж']]
            locators = []
            bands = [(m[1] - 8, marks[i+1][1] - 8 if i+1 < len(marks) else end) for i,m in enumerate(marks)]
            # The first block on the next page can be an unnumbered continuation.
            if pi and any(w[0] > boundaries[0] and w[1] < bands[0][0] - 5 for w in words):
                bands.insert(0, (0, bands[0][0]))
            for top,bottom in bands:
                cols = [[] for _ in range(5)]
                for w in sorted(words, key=lambda w:(round(w[1]/4),w[0])):
                    if top <= w[1] < bottom:
                        col = sum((w[0]+w[2])/2 >= x for x in boundaries)
                        cols[col].append(w)
                values=[]
                for col in cols:
                    lines=[]
                    for w in col:
                        if not lines or abs(lines[-1][0]-w[1]) > 5: lines.append([w[1],[]])
                        lines[-1][1].append(w[4])
                    values.append('\n'.join(' '.join(t) for _,t in lines))
                rows.append(values)
                locators.append({'top': top, 'bottom': bottom, 'words': [list(w) for col in cols for w in col]})
            tables.append({'page':pi+1,'table_index':pi,'rows':rows,'word_cells':locators,
                           'method':'pdf_word_coordinates','needs_review':True})
    return tables
