"""The HPC three-paragraph D4 prompt and field-wise live retrieval."""
from hashlib import sha256
from pathlib import Path
import re

import numpy as np

from .engine import Cancelled, SECTIONS


PROTOCOL = 'd4-hpc-three-field-v1'
FIELDS = ('Products and services', 'Customers', 'Revenue model')
PROBES = ('What products and services does the company offer and what role does it perform?',
          'Who buys or uses the offerings, including paying customers, distributors and end users?',
          'How does the company earn revenue, and what payment arrangements or contract terms are disclosed?')
MISSING = 'Not stated in the supplied excerpt.'
PROMPT_PATH = Path(__file__).with_name('d4_rewrite.txt')


def parse_profile(text):
    # The labels and validation are identical to the HPC worker's parser.
    pattern = r'(?im)^\s*(?:\d+[.)]\s*)?(?:\*\*|#{1,3}\s*)?(Products and services|Customers|Revenue model)(?:\*\*)?\s*:?\s*(?:\*\*)?\s*'
    hits = list(re.finditer(pattern, text))
    if [m[1].casefold() for m in hits] != [k.casefold() for k in FIELDS] or text[:hits[0].start()].strip():
        raise ValueError('Expected the three requested field labels.')
    fields = {k: text[m.end():(hits[i+1].start() if i < 2 else None)].strip()
              for i, (k, m) in enumerate(zip(FIELDS, hits))}
    if not all(fields.values()) or all(value == MISSING for value in fields.values()):
        raise ValueError('No usable company profile.')
    return fields


def select_profile_chunks(engine, target):
    probes = np.column_stack([engine.encode(text) for text in PROBES])
    evidence = []
    for section in SECTIONS:
        index = engine.indices['semantic'][section]
        if target not in index.rows:
            continue
        scores = index.vectors(target) @ probes
        for pos, values in enumerate(scores):
            evidence.append((section, pos, values))
    orders = [sorted(range(len(evidence)), key=lambda j: -evidence[j][2][d]) for d in range(3)]
    selected = []
    for level in range(len(evidence)):
        for order in orders:
            j = order[level]
            if j not in selected:
                selected.append(j)
            if len(selected) == 10:
                break
        if len(selected) == 10:
            break
    return [dict(engine.evidence('semantic', evidence[j][0], target, evidence[j][1], context=0),
                 field_cosines=evidence[j][2].tolist()) for j in selected]


def prepare_profile(engine, target, question):
    chunks = select_profile_chunks(engine, target)
    template = PROMPT_PATH.read_text()
    def prompt():
        excerpt = '\n\n'.join(f"[{c['section']} {c['chunk_index']}] {c['text']}" for c in chunks)
        return template.replace('{{question}}', question).replace('{{filing_excerpt}}', excerpt)
    # Match the 8192-token HPC context, with room for the local chat template.
    if engine.openai_client is None:
        while len(chunks) > 1 and engine.token_count(prompt()) + 900 + 128 > 8192:
            chunks.pop()
    messages = [{'role': 'user', 'content': prompt()}]
    raw, receipt = engine.call_llm_text(messages, 900)
    replies = [raw]
    try:
        fields = parse_profile(raw)
    except ValueError:
        messages += [{'role': 'assistant', 'content': raw}, {'role': 'user', 'content':
            'Return exactly the three requested labeled paragraphs in order, using only the original excerpts.'}]
        raw, receipt = engine.call_llm_text(messages, 900)
        replies.append(raw)
        fields = parse_profile(raw)
    labels = [k for k in FIELDS if fields[k] != MISSING]
    # Validate the same per-field 510-content-token BGE limit before retrieval.
    for label in labels:
        engine.encode(fields[label])
    specification = dict(scope='company', scope_detail='', criterion_mode='profile_overlap',
                         retrieval_query=' '.join(fields[k] for k in labels),
                         criteria=[k + ' — ' + fields[k] for k in FIELDS],
                         reporting_preferences=[], d4_fields=fields)
    receipt.update(protocol=PROTOCOL, prompt_sha256=sha256(template.encode()).hexdigest(),
                   excerpt_chunks=chunks, raw_replies=replies)
    return specification, receipt


def field_evidence(engine, queries, anchors, gvkey, prefix='E'):
    evidence = {}
    for label, query in queries.items():
        for item in engine.evidence_bundle(gvkey, query, anchors[label], prefix):
            key = item['section'], item['start'], item['end']
            if key not in evidence:
                evidence[key] = dict(item, id=prefix + str(len(evidence)), d4_fields=[])
            evidence[key]['d4_fields'].append(label)
    return list(evidence.values())


def initial(engine, target, fields, update, cancelled, *, limit):
    if cancelled():
        raise Cancelled()
    update('Ranking companies separately on products, customers, and revenue model…')
    queries = {label: engine.encode(fields[label]) for label in FIELDS if fields[label] != MISSING}
    labels = list(queries)
    anchors = {label: engine.anchors(target, query, 'semantic')[0] for label, query in queries.items()}
    order, scores, components = engine.packed_semantic.rank_fields(
        target, np.column_stack(list(queries.values())), cancelled)
    candidates = []
    for rank, (gvkey, score, values) in enumerate(zip(order[:limit], scores[:limit], components[:limit]), 1):
        if cancelled():
            raise Cancelled()
        candidates.append(dict(engine.company(gvkey), retrieval_rank=rank, review_rank=rank,
                               semantic_score=score, field_scores=dict(zip(labels, values)),
                               evidence=field_evidence(engine, queries, anchors, gvkey), review=None, round=1))
    template = PROMPT_PATH.read_bytes()
    return dict(strategy=PROTOCOL, protocol=PROTOCOL, target=engine.company(target),
                question_en=' '.join(fields[label] for label in labels), candidates=candidates,
                target_evidence=field_evidence(engine, queries, anchors, target, 'T'),
                d4_profile=dict(fields=fields, fields_used=labels, protocol=PROTOCOL,
                                prompt_sha256=sha256(template).hexdigest()),
                anchors={'semantic': []}, full_rankings={'d4_fieldwise': order},
                ranked_company_count=len(order), review_k=limit, saved_question_key=False,
                retrieval_source='Live D4 · HPC three-field method on local filing indexes',
                manifest_sha256=engine.manifest_hash,
                index_hashes={section: index.hash for section, index in engine.indices['semantic'].items()})
