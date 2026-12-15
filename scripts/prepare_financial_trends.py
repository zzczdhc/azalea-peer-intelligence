"""Prepare historical company ratios from the local SEC statement archives."""
import argparse
from collections import defaultdict
from datetime import date
import json
from pathlib import Path
from zipfile import ZipFile

from peer_lab.financials import FIELDS, archive_rows
from peer_lab.server import write_json
from scripts.prepare_margin_history import REVENUE_TAGS, archive_facts


NUMERATORS = {
    'gross_margin': 'gross_profit', 'operating_margin': 'operating_income',
    'net_margin': 'net_income', 'cash_flow_margin': 'operating_cash_flow',
}
TAGS = {tag.encode(): tag for tag in REVENUE_TAGS}
for field in (*NUMERATORS.values(), 'cost_of_revenue'):
    TAGS.update({tag.encode(): tag for tag in FIELDS[field]})


def annual_fields(values, tags):
    for tag in tags:
        if tag in values:
            facts = values[tag]
            return (tag, next(iter(facts))) if len(facts) == 1 else (None, None)
    return None, None


def panel(archives, issuers):
    companies = defaultdict(lambda: defaultdict(dict))
    fiscal_years = {}
    for path in archives:
        with ZipFile(path) as archive:
            filings = {r['adsh']: r for r in archive_rows(archive, 'sub')
                       if r['cik'] in issuers and r['form'] == '10-K'
                       and r['period'].isdecimal() and r['fy'].isdecimal()}
            fiscal_years.update({a: int(r['fy']) for a, r in filings.items()})
            facts = archive_facts(archive, filings, TAGS)
        for accession, periods in facts.items():
            filing = filings[accession]
            ends = {}
            for end in periods:
                period = date.fromisoformat(end)
                age = (date.fromisoformat(filing['period']) - period).days
                prior_years = round(age / 365.25)
                if 0 <= prior_years <= 3 and abs(age - prior_years * 365.25) <= 32:
                    year = int(filing['fy']) - prior_years
                    ends[year] = end if year not in ends else None
            for year, end in ends.items():
                if end is None or year < 2018:
                    continue
                values = periods[end]
                revenue_tag, revenue = annual_fields(values, REVENUE_TAGS)
                if revenue is None or revenue <= 0:
                    continue
                ratios = {}
                for metric, field in NUMERATORS.items():
                    _, amount = annual_fields(values, FIELDS[field])
                    if amount is None and field == 'gross_profit' and not any(tag in values for tag in FIELDS[field]):
                        _, cost = annual_fields(values, FIELDS['cost_of_revenue'])
                        if cost is not None:
                            amount = revenue - cost
                    if amount is not None:
                        ratios[metric] = amount / revenue
                if prior_end := ends.get(year - 1):
                    _, previous = annual_fields(periods[prior_end], [revenue_tag])
                    if previous is not None and previous > 0:
                        ratios['revenue_growth'] = revenue / previous - 1
                filed = date.fromisoformat(filing['filed']).isoformat()
                company_year = companies[issuers[filing['cik']]][year]
                filing_url = (f"https://www.sec.gov/Archives/edgar/data/{int(filing['cik'])}/"
                              f"{accession.replace('-', '')}/{accession}-index.htm")
                for metric, value in ratios.items():
                    old = company_year.get(metric)
                    if old is None or (filed, accession) < (old['filed'], old['accession']):
                        company_year[metric] = dict(value=value, period=date.fromisoformat(end).isoformat(),
                                                    filed=filed, source_url=filing_url, accession=accession)
        print(path.name, len(filings), len(companies), flush=True)
    return dict(companies=companies, fiscal_years=fiscal_years, archives=[p.name for p in archives])


def merge_panels(base, extra):
    for issuer, years in extra['companies'].items():
        base_years = base['companies'].setdefault(str(issuer), {})
        for year, metrics in years.items():
            current = base_years.setdefault(str(year), {})
            for name, fact in metrics.items():
                previous = current.get(name)
                if previous is None or (fact['filed'], fact['accession']) < (previous['filed'], previous['accession']):
                    current[name] = fact
    for accession, year in extra['fiscal_years'].items():
        if base['fiscal_years'].setdefault(accession, year) != year:
            raise ValueError(f'Conflicting fiscal years for {accession}')
    base['archives'] = sorted(set(base['archives']) | set(extra['archives']))
    return base


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('archives', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--base-panel', type=Path)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_bytes())
    issuers = {str(int(c['cik'])): c['gvkey'] for c in manifest['candidates']}
    archives = sorted(args.archives.glob('20[0-9][0-9]q[1-4].zip'))
    if not archives:
        parser.error('No local SEC statement archives were found.')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    data = panel(archives, issuers)
    if args.base_panel:
        data = merge_panels(json.loads(args.base_panel.read_bytes()), data)
    write_json(args.output, data)


if __name__ == '__main__':
    main()
