"""Read completed HPC section embeddings and rank each imported cohort separately."""
from array import array
from functools import lru_cache
import json
import math
from pathlib import Path
import sqlite3
import sys

SECTIONS = {'business': 'Business', 'risk': 'Risk Factors', 'mda': 'MD&A'}


@lru_cache(maxsize=4)
def _corpus(directory, stamps):
    root = Path(directory)
    audit = json.loads((root / 'audit.json').read_text())
    config = json.loads((root / 'config.json').read_text())
    if audit.get('completed') is not True or config != audit.get('config'):
        raise ValueError('The imported embedding run is incomplete or its configuration does not match.')
    dimensions = audit['dimensions']
    if config.get('section') not in SECTIONS or not isinstance(dimensions, int) or dimensions <= 0:
        raise ValueError('The imported result is not a valid section embedding corpus.')
    with sqlite3.connect((root / (config['section']+'_dense.sqlite')).as_uri() + '?mode=ro', uri=True) as db:
        rows = db.execute('SELECT year,gvkey,adsh,filed,vector,run_id FROM vectors ORDER BY gvkey').fetchall()
    if len(rows) != audit['documents'] or len(rows) != config['records'] or not rows:
        raise ValueError('The imported vector count does not match the completion audit.')
    years = {row[0] for row in rows}
    if len(years) != 1:
        raise ValueError('The imported result must contain one filing year.')
    vectors = {}
    for year, gvkey, adsh, filed, blob, run_id in rows:
        if run_id != audit['run_id'] or len(blob) != dimensions * 4:
            raise ValueError('An imported vector does not match the audited run or dimension.')
        vector = array('f')
        vector.frombytes(blob)
        if sys.byteorder != 'little':
            vector.byteswap()
        norm = math.fsum(value * value for value in vector)
        if not math.isfinite(norm) or abs(norm - 1) > 0.0001:
            raise ValueError('An imported vector is non-finite or not L2-normalized.')
        vectors[gvkey] = (vector, adsh, filed)
    return audit, years.pop(), vectors


def _load(data, year, section):
    if section not in SECTIONS:
        raise ValueError('Invalid embedding section.')
    root = (Path(data) / ('dense-' + section + '-' + str(year))).resolve()
    files = [root / name for name in (section+'_dense.sqlite', 'audit.json', 'config.json')]
    if not all(path.is_file() for path in files):
        raise FileNotFoundError(f'{SECTIONS[section]} embeddings have not been imported for {year}. Select an imported year.')
    audit, imported_year, vectors = _corpus(str(root), tuple((p.stat().st_mtime_ns, p.stat().st_size) for p in files))
    if imported_year != year:
        raise ValueError('The imported filing year does not match the selected year.')
    if audit['config']['section'] != section:
        raise ValueError('The imported section does not match the selected section.')
    return audit, vectors


def dense_status(data, year, section='business'):
    try:
        audit, vectors = _load(data, year, section)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        return dict(available=False, year=year, section=section, reason=str(error))
    return dict(available=True, year=year, documents=len(vectors), dimensions=audit['dimensions'],
                model=audit['config']['model'], revision=audit['config']['revision'],
                run_id=audit['run_id'], section=section, section_label=SECTIONS[section])


def dense_neighbours(data, db, year, gvkey, k=10, section='business'):
    try:
        audit, vectors = _load(data, year, section)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        return dict(available=False, year=year, section=section, reason=str(error))
    if gvkey not in vectors:
        return dict(available=False, year=year, section=section,
                    reason=f'No imported {SECTIONS[section]} embedding for this company and year. Missing scores are not zero.')
    focal, accession, filed = vectors[gvkey]
    scores = [(max(-1.0, min(1.0, math.fsum(a * b for a, b in zip(focal, vector)))), peer, adsh, date)
              for peer, (vector, adsh, date) in vectors.items() if peer != gvkey]
    scores.sort(key=lambda row: (-row[0], row[1]))
    peers = []
    for rank, (score, peer, adsh, date) in enumerate(scores[:k], 1):
        identity = db.execute('SELECT name,ticker FROM identities WHERE gvkey=?', (peer,)).fetchone()
        cik = adsh.split('-')[0].lstrip('0') or '0'
        peers.append(dict(rank=rank, gvkey=peer, score=score, adsh=adsh, filed=date,
                          name=identity[0] if identity else None, ticker=identity[1] if identity else None,
                          source_url=f'https://www.sec.gov/Archives/edgar/data/{cik}/{adsh.replace("-", "")}/{adsh}-index.htm'))
    return dict(available=True, year=year, gvkey=gvkey, peers=peers, total_candidates=len(scores),
                documents=len(vectors), dimensions=audit['dimensions'], model=audit['config']['model'],
                revision=audit['config']['revision'], run_id=audit['run_id'],
                focal_filed=filed, focal_accession=accession, section=section, section_label=SECTIONS[section])
