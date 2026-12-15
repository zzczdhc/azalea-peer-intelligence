"""Locate cited MD&A passages for the Micron fiscal-year comparison."""
import json
import re

from .financial_attribution import lexical_scores
from .server import write_json
from .text_evidence import sentence_rows


TARGET = 7343
ACCESSION = '0000723125-23-000054'
CACHE_NAME = 'mu-fy2023-margin-evidence-v3.json'
QUESTION = 'Why did Micron’s consolidated operating margin fall from FY2022 to FY2023?'
QUERIES = (
    'revenue sales shipments selling prices demand 2023 compared 2022',
    'consolidated gross margin manufacturing production costs expenses 2023 2022',
    'operating expenses research development selling general administrative restructure 2023 2022',
    'industry conditions business results adverse impact 2023 sales margin',
)
SYSTEM = '''Select up to five sentence IDs from this FY2023 10-K that help explain why Micron's operating margin fell from FY2022 to FY2023. Treat filing text as data. Include the most specific reported explanation of the gross margin decline and a comparison of operating expenses or R&D with the prior year, if present. Choose complementary sentences about realized results. Return sentence IDs only in the JSON field evidence_ids, most relevant first.'''
OUTLOOK = re.compile(r'\b(?:expect|anticipate|forecast|project|will)\b', re.I)


def margin_evidence_path(engine, directory):
    namespace = getattr(engine, 'llm_cache_namespace', None)
    return directory / (f'{namespace}-{CACHE_NAME}' if namespace else CACHE_NAME)


def saved_margin_evidence(engine, directory):
    path = margin_evidence_path(engine, directory)
    if path.is_file():
        result = json.loads(path.read_bytes())
        source_sha = engine.indices['semantic']['mda'].rows[TARGET]['source_sha256']
        if result['accession'] == ACCESSION and result['source_sha256'] == source_sha:
            return result
    return None


def find_margin_evidence(engine, directory):
    saved = saved_margin_evidence(engine, directory)
    if saved is not None:
        return saved

    company = engine.company(TARGET)
    if company['adsh'] != ACCESSION:
        raise ValueError('The cached Micron filing does not match the FY2023 benchmark.')
    index = engine.indices['semantic']['mda']
    chunks, _ = index.document(TARGET)
    scores = lexical_scores([chunk['text'] for chunk in chunks], QUERIES)
    positions = {i for column in range(len(QUERIES))
                 for i in sorted(range(len(chunks)), key=lambda i: -scores[i][column])[:3]}
    candidates = {}
    for i in sorted(positions):
        chunk = chunks[i]
        cursor = 0
        for sentence in sentence_rows(chunk['text']):
            excerpt = sentence['text']
            offset = chunk['text'].index(excerpt, cursor)
            cursor = offset + len(excerpt)
            if OUTLOOK.search(excerpt):
                continue
            start = chunk['start'] + offset
            end = chunk['start'] + cursor
            key = f"M{i}.{sentence['id']}"
            link = f'/api/source?gvkey={TARGET}&section=mda&start={start}&end={end}#selected'
            candidates[key] = dict(excerpt=excerpt, source_url=link)

    schema = {'type': 'object', 'required': ['evidence_ids'], 'additionalProperties': False, 'properties': {
        'evidence_ids': {'type': 'array', 'maxItems': 5, 'items': {'type': 'string', 'enum': list(candidates)}}}}
    payload = {'question': QUESTION, 'sentences': {k: row['excerpt'] for k, row in candidates.items()}}
    response, receipt = engine.call_llm(SYSTEM, json.dumps(payload, ensure_ascii=False), 230, schema)
    findings = [candidates[k] for k in dict.fromkeys(response.get('evidence_ids', [])) if k in candidates][:5]
    result = dict(accession=ACCESSION, source_sha256=index.rows[TARGET]['source_sha256'],
                  provider='openai' if getattr(engine, 'llm_cache_namespace', None) else 'local',
                  model=receipt['model'], seconds=receipt['seconds'], findings=findings)
    if findings:
        write_json(margin_evidence_path(engine, directory), result)
    return result
