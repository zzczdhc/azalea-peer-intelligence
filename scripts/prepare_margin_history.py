"""Build an annual operating-margin panel from local SEC statement data sets."""
import argparse
from collections import defaultdict
from datetime import date
import json
from math import isfinite
from pathlib import Path
from zipfile import ZipFile

from peer_lab.financials import FIELDS, archive_rows
from peer_lab.server import write_json

REVENUE_TAGS = FIELDS['revenue'] + ['RegulatedAndUnregulatedOperatingRevenue']
INCOME_TAG = 'OperatingIncomeLoss'
TAGS = {tag.encode(): tag for tag in [*REVENUE_TAGS, INCOME_TAG]}


def archive_facts(archive, accessions, tags=TAGS):
    facts = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
    with archive.open('num.txt') as stream:
        header = next(stream).decode('utf-8-sig').strip().split('\t')
        fields = {name: header.index(name) for name in ('version', 'ddate', 'qtrs', 'uom', 'coreg', 'value')}
        segments = header.index('segments') if 'segments' in header else None
        wanted = {a.encode(): a for a in accessions}
        for line in stream:
            accession, _, tail = line.partition(b'\t')
            if accession not in wanted or tail.partition(b'\t')[0] not in tags:
                continue
            cells = line.rstrip(b'\r\n').split(b'\t')
            if (cells[fields['qtrs']] != b'4' or cells[fields['uom']] != b'USD'
                    or cells[fields['coreg']] or (segments is not None and cells[segments])
                    or not cells[fields['version']].startswith(b'us-gaap/')):
                continue
            try:
                value = float(cells[fields['value']])
            except ValueError:
                continue
            if isfinite(value):
                facts[wanted[accession]][cells[fields['ddate']].decode()][tags[cells[1]]].add(value)
    return facts


def archive_panel(archives, issuers):
    panel = defaultdict(dict)
    for path in archives:
        with ZipFile(path) as archive:
            filings = {row['adsh']: row for row in archive_rows(archive, 'sub')
                       if row['cik'] in issuers and row['form'] == '10-K'
                       and row['period'].isdecimal() and row['fy'].isdecimal()}
            facts = archive_facts(archive, filings)
        for accession, periods in facts.items():
            row = filings[accession]
            for end, values in periods.items():
                period = date.fromisoformat(end)
                age_days = (date.fromisoformat(row['period']) - period).days
                years_back = round(age_days / 365.25)
                if not 0 <= years_back <= 3 or abs(age_days - 365.25 * years_back) > 32:
                    continue
                revenues = next((values[tag] for tag in REVENUE_TAGS if tag in values), ())
                income = values.get(INCOME_TAG, ())
                if len(revenues) != 1 or len(income) != 1 or next(iter(revenues)) <= 0:
                    continue
                gvkey = issuers[row['cik']]
                fiscal_year = int(row['fy']) - years_back
                filed = date.fromisoformat(row['filed']).isoformat()
                prior = panel[gvkey].get(fiscal_year)
                if prior and (prior['filed'], prior['accession']) <= (filed, accession):
                    continue
                panel[gvkey][fiscal_year] = {
                    'period': period.isoformat(), 'filed': filed, 'accession': accession,
                    'revenue': next(iter(revenues)), 'operating_income': next(iter(income)),
                    'source_url': (f"https://www.sec.gov/Archives/edgar/data/{int(row['cik'])}/"
                                   f"{accession.replace('-', '')}/{accession}-index.htm"),
                }
        print(path.name, len(filings), len(panel), flush=True)
    return panel


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('archives', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    companies = json.loads(args.manifest.read_bytes())['candidates']
    issuers = {str(int(company['cik'])): str(company['gvkey']) for company in companies}
    archives = sorted(args.archives.glob('20[0-9][0-9]q[1-4].zip'))
    if not archives:
        parser.error('No SEC quarter archives were found.')
    panel = archive_panel(archives, issuers)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    write_json(args.output, {'companies': panel, 'archives': [path.name for path in archives]})


if __name__ == '__main__':
    main()
