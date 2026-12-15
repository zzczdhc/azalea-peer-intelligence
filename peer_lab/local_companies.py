"""Attach prepared local filing data without changing the frozen research corpus."""
import hashlib
import json
from pathlib import Path


def attach_local_companies(engine, filing_facts):
    path = engine.eval_root / 'local_companies.json'
    if not path.is_file():
        return
    data = json.loads(path.read_text())
    if data.get('version') != 1 or not isinstance(data.get('companies'), list):
        raise ValueError('local_companies.json must contain version 1 and a companies list.')
    additions, sections = {}, {section: {} for section in ('business', 'risk', 'mda')}
    ciks = {int(c['cik']) for c in engine.companies.values()}
    for item in data['companies']:
        company = {key: value for key, value in item.items() if key != 'sections'}
        g, cik = int(company['gvkey']), int(company['cik'])
        if g in engine.companies or g in additions or cik in ciks:
            raise ValueError(f'Duplicate local company identity: {g}')
        accession = company['adsh']
        if accession not in filing_facts:
            raise ValueError(f'Missing exact-accession identity for local company {g}')
        name, sic = filing_facts[accession]
        company.update(gvkey=g, cik=cik, name=name, sic=sic, sic3=sic[:3])
        rows = item.get('sections', {})
        if 'business' not in rows:
            raise ValueError(f'Local company {g} needs prepared Business text and vectors.')
        for section, record in rows.items():
            if section not in sections or record.get('gvkey') != g or record.get('chunks', 0) < 1:
                raise ValueError(f'Invalid local section index: {g}/{section}')
            row = dict(record)
            for kind in ('metadata', 'vectors'):
                source = Path(row[f'{kind}_path'])
                if not source.is_absolute():
                    source = path.parent / source
                if not source.is_file():
                    raise ValueError(f'Missing local {section} {kind} file for {g}')
                digest = hashlib.sha256(source.read_bytes()).hexdigest()
                if digest != row[f'{kind}_sha256']:
                    raise ValueError(f'Local {section} {kind} hash mismatch for {g}')
                row[f'{kind}_path'] = str(source.resolve())
            if section == 'business' and row['source_sha256'] != company['source_sha256']:
                raise ValueError(f'Local Business source mismatch for {g}')
            sections[section][g] = row
        ciks.add(cik)
        additions[g] = company
    # Validate the entire supplement before changing the engine.
    engine.companies.update(additions)
    for section, rows in sections.items():
        if not rows:
            continue
        index = engine.indices['semantic'][section]
        index.rows.update(rows)
        index.chunk_count += sum(row['chunks'] for row in rows.values())
        index.hash = hashlib.sha256((index.hash + json.dumps(rows, sort_keys=True)).encode()).hexdigest()
    engine.manifest_hash = hashlib.sha256((engine.manifest_hash + path.read_text()).encode()).hexdigest()
