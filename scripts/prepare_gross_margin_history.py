"""Plan historical D4 retrieval using exact, then-public annual accessions."""
import argparse
from collections import Counter, defaultdict
from datetime import date, timedelta
import json
from pathlib import Path
from zipfile import ZipFile

from peer_lab.engine import SECTIONS
from peer_lab.financials import archive_rows
from peer_lab.gross_margin_forecast import gross_margin_forecast
from peer_lab.server import write_json


MAX_FILING_AGE_DAYS = 400


def read_sources(source_paths, accessions):
    sources = {}
    for section, source in zip(SECTIONS, source_paths, strict=True):
        if source.is_file():
            with ZipFile(source) as archive:
                entries = {entry.filename for entry in archive.infolist()
                           if entry.filename.endswith('.txt')}
            paths = ((Path(name).stem, name) for name in entries)
        elif source.is_dir():
            paths = ((item.stem, str(item.relative_to(source))) for item in source.glob('*/*.txt'))
        else:
            raise FileNotFoundError(f'Missing {section} filing source: {source}')
        selected = {}
        for accession, name in paths:
            if accession not in accessions:
                continue
            if accession in selected:
                raise ValueError(f'Multiple {section} source entries for {accession}')
            selected[accession] = name
        sources[section] = dict(path=str(source), entries=selected)
    return sources


def read_filings(archives, companies):
    by_cik = {str(int(company['cik'])): company for company in companies}
    filings = {}
    for path in archives:
        with ZipFile(path) as archive:
            for row in archive_rows(archive, 'sub'):
                company = by_cik.get(row['cik'])
                if not company or row['form'] != '10-K' or not row['fy'].isdecimal():
                    continue
                cik, accession = row['cik'], row['adsh']
                if not (row['filed'].isdecimal() and row['period'].isdecimal()):
                    continue
                filed, period = [date.fromisoformat(row[field]).isoformat()
                                 for field in ('filed', 'period')]
                sic = row['sic'].zfill(4) if row['sic'].isdecimal() else ''
                filing = dict(gvkey=company['gvkey'], ticker=company['ticker'], name=row['name'],
                              filed=filed, period=period, year=int(row['fy']), adsh=accession,
                              sic3=sic[:3], values={'gross_margin': None},
                              source_url=f'https://www.sec.gov/Archives/edgar/data/{cik}/'
                                         f'{accession.replace("-", "")}/{accession}-index.htm')
                if accession in filings and filings[accession] != filing:
                    raise ValueError(f'Conflicting financial metadata for {accession}')
                filings[accession] = filing
    return filings


def latest_visible(filings, target):
    cutoff = date.fromisoformat(target['filed'])
    by_issuer = {}
    for row in filings:
        age = (cutoff - date.fromisoformat(row['filed'])).days
        if not 0 <= age <= MAX_FILING_AGE_DAYS or row['period'] >= row['filed']:
            continue
        issuer = row['gvkey']
        previous = by_issuer.get(issuer)
        if not previous or (row['period'], row['filed'], row['adsh']) > (
                previous['period'], previous['filed'], previous['adsh']):
            by_issuer[issuer] = row
    by_issuer[target['gvkey']] = target
    return by_issuer


def missing_filing_quarters(cutoff, archive_names):
    end = date.fromisoformat(cutoff)
    start = end - timedelta(days=MAX_FILING_AGE_DAYS)
    quarters = [date(year, month, 1) for year in range(start.year, end.year + 1)
                for month in (1, 4, 7, 10)]
    first_quarter = date(start.year, 1 + (start.month - 1)//3 * 3, 1)
    needed = [f'{q.year}q{1 + (q.month - 1)//3}.zip' for q in quarters if first_quarter <= q <= end]
    return [name for name in needed if name not in archive_names]


def prepare(workspace, source_paths, extra_archives=None, finance=None):
    data = workspace/'data'
    finance = finance or workspace/'outputs/peer-chat/financials'
    companies = json.loads((data/'candidate_manifest.json').read_bytes())['candidates']
    targets = {p['target'] for p in json.loads(
        (Path(__file__).resolve().parents[1]/'examples/questions.json').read_bytes())}
    archive_paths = [data/'sic-source']
    if extra_archives:
        archive_paths.append(extra_archives)
    archives = sorted(p for directory in archive_paths for p in directory.glob('20[0-9][0-9]q[1-4].zip'))
    archive_names = [p.name for p in archives]
    if len(archive_names) != len(set(archive_names)):
        raise ValueError('Provide only one copy of each SEC archive')
    filings = read_filings(archives, companies)
    sources = read_sources(source_paths, filings.keys())
    business = sources['business']['entries']
    already_indexed = {c['adsh'] for c in companies}
    snapshots = []
    needed_by_year = defaultdict(set)
    for target in sorted(filings.values(), key=lambda r: (r['filed'], r['gvkey'])):
        if target['gvkey'] not in targets or target['filed'] < '2022-01-01':
            continue
        peers = latest_visible(filings.values(), target)
        case = gross_margin_forecast(finance, target['gvkey'], peers, peers, lambda: ())
        active = case['status'] == 'ready' and case['actual'] is not None
        cohort = [row['adsh'] for row in peers.values() if row['adsh'] in business]
        state = ('pending_vectors' if target['adsh'] in business else 'missing_target_text') if active else (
            'missing_actual' if case['status'] == 'ready' else 'missing_target_margin')
        snapshot = dict(target=target['gvkey'], ticker=target['ticker'], year=target['year'],
                        cutoff=target['filed'], accession=target['adsh'], status=state,
                        filing_company_count=len(peers),
                        missing_filing_quarters=missing_filing_quarters(target['filed'], archive_names),
                        text_company_count=len(cohort), unindexed_count=len(set(cohort) - already_indexed))
        if case['status'] == 'ready':
            snapshot.update(baseline=case['base'], actual=case['actual'], sic3=case['sic3'])
        if state == 'pending_vectors':
            snapshot.update(peer_accessions=sorted(row['adsh'] for row in peers.values()),
                            text_accessions=sorted(cohort))
            needed_by_year[target['filed'][:4]].update(cohort)
        snapshots.append(snapshot)
    return dict(archives=archive_names, cohorts=snapshots, filings=filings,
                sources=sources, indexed_accessions=sorted(already_indexed),
                new_accessions_by_cutoff_year={y: len(a - already_indexed) for y,a in sorted(needed_by_year.items())},
                status_counts=dict(Counter(row['status'] for row in snapshots)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--business', type=Path, required=True)
    parser.add_argument('--risk', type=Path, required=True)
    parser.add_argument('--mda', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--extra-archives', type=Path)
    parser.add_argument('--financial-dir', type=Path)
    args = parser.parse_args()
    report = prepare(args.workspace, [args.business, args.risk, args.mda],
                     args.extra_archives, args.financial_dir)
    write_json(args.output, report)
    print(json.dumps({key:report[key] for key in ('status_counts','new_accessions_by_cutoff_year')}, indent=2))


if __name__ == '__main__':
    main()
