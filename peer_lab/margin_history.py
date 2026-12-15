"""Operating margins from annual filings and fixed-cohort comparisons."""
from functools import lru_cache
import json
from statistics import mean, median


@lru_cache(maxsize=4)
def read_panel(sources):
    companies = {}
    for path, _ in sources:
        for gvkey, years in json.loads(path.read_bytes())['companies'].items():
            rows = companies.setdefault(int(gvkey), {})
            for fiscal_year, row in years.items():
                year = int(fiscal_year)
                if year < 2018 or row['revenue'] <= 0:
                    continue
                if year not in rows or row['filed'] < rows[year]['filed']:
                    rows[year] = {**row, 'margin': row['operating_income'] / row['revenue']}
    return companies


def five_year_forecasts(records):
    forecasts = []
    for last_year in sorted(records):
        years = range(last_year - 4, last_year + 1)
        cutoff = records[last_year]['filed']
        if any(year not in records or records[year]['filed'] > cutoff for year in years):
            continue
        values = [records[year]['margin'] for year in years]
        center = mean(values)
        slope = sum((i - 2) * value for i, value in enumerate(values)) / 10
        forecast = center + 3 * slope
        actual = records.get(last_year + 1)
        if actual and actual['filed'] <= cutoff:
            continue
        forecasts.append(dict(year=last_year + 1, start_year=last_year - 4, as_of=cutoff,
                              fit_start=center - 2 * slope, prediction=forecast,
                              actual=actual['margin'] if actual else None))
    return forecasts


def load_panel(directory):
    sources = tuple((path, path.stat().st_mtime_ns)
                    for name in ('annual-margin-sec.json', 'annual-margin-supplement.json')
                    if (path := directory / name).is_file())
    return read_panel(sources)


def sic3_members(companies, target):
    code = companies[target]['sic3']
    return [g for g, company in companies.items() if g != target and company['sic3'] == code]


def paired_margin_change(directory, companies, target, selected_peers, years):
    panel = load_panel(directory)
    first, last = years

    def paired_row(gvkey):
        records = panel.get(gvkey, {})
        if first not in records or last not in records:
            return None
        start, end = records[first], records[last]
        company = companies[gvkey]
        return dict(gvkey=gvkey, ticker=company.get('ticker') or company.get('name') or str(gvkey),
                    start=start, end=end, change=end['margin'] - start['margin'])

    own = paired_row(target)
    if own is None:
        return None

    def benchmark(ids):
        rows = [row for gvkey in ids if (row := paired_row(gvkey)) is not None]
        change = median(row['change'] for row in rows) if rows else None
        return dict(rows=rows, eligible_count=len(ids), count=len(rows), change=change,
                    extra_decline=change - own['change'] if change is not None else None)

    peers = sorted((set(selected_peers) & companies.keys()) - {target})
    d4 = benchmark(peers)
    sic3 = benchmark(sic3_members(companies, target))
    return dict(years=years, target=own, d4=d4, sic3=dict(sic3, code=companies[target]['sic3']))


def margin_history(directory, companies, target, selected_peers):
    panel = load_panel(directory)
    own = panel.get(target, {})
    if not own:
        return None
    code = companies[target]['sic3']
    same_sic = sic3_members(companies, target)
    rows = []
    for year in range(min(own), max(own) + 1):
        peers = [panel[g][year]['margin'] for g in selected_peers if year in panel.get(g, {})]
        industry = [panel[g][year]['margin'] for g in same_sic if year in panel.get(g, {})]
        rows.append(dict(year=year, target=own.get(year), peer_median=median(peers) if peers else None,
                         peer_count=len(peers), sic_median=median(industry) if industry else None,
                         sic_count=len(industry)))
    return dict(rows=rows, sic3=code, forecasts=five_year_forecasts(own),
                peer_total=len(selected_peers), sic_total=len(same_sic))
