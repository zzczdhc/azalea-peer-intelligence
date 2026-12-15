"""Source-preserving sentence IDs for peer and financial evidence."""
from bisect import bisect_left, bisect_right
from functools import lru_cache
import re


@lru_cache(maxsize=256)
def sentence_boundaries(text):
    """Use the punctuation and abbreviation rules of the semantic index."""
    boundaries = [0]
    for match in re.finditer(r'[.!?]+["’”\)\]]*(?:\s+|$)', text):
        punctuation = re.match(r'[.!?]+', match.group()).group()
        if punctuation == '.':
            end = match.start() + 1
            if re.search(r'(?i:\b(?:Mr|Mrs|Ms|Dr|Prof|Inc|Corp|Co|Ltd|Jr|Sr|vs|etc)\.|\bItem\s+\d+\.)$|'
                         r'\b[A-Z]\.$|(?:\b[a-zA-Z]\.){2,}$', text[max(0, end-32):end]):
                continue
        boundaries.append(match.end())
    if boundaries[-1] != len(text):
        boundaries.append(len(text))
    return tuple(boundaries)


def complete_sentence_span(text, start, end):
    boundaries = sentence_boundaries(text)
    return boundaries[bisect_right(boundaries, start) - 1], boundaries[bisect_left(boundaries, end)]


def sentence_rows(text):
    # Keep source wording exactly. Bound long sentence fragments without dropping
    # any non-whitespace source content or giving the model a copy-writing task.
    rows=[]
    for part in re.split(r'(?<=[.!?])\s+(?=[A-Z0-9“"])|\n+',text):
        part=part.strip()
        while len(part)>600:
            cut=part.rfind(' ',0,600)
            if cut<1:cut=600
            rows.append({'id':len(rows)+1,'text':part[:cut]});part=part[cut:].strip()
        if part:rows.append({'id':len(rows)+1,'text':part})
    assert rows and all(row['text'] in text for row in rows)
    return rows
