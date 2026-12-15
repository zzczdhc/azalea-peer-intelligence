"""Five fiscal years of target ratios and peer-group medians."""
from functools import lru_cache
import json

from .financials import METRICS, summarize_peer_values
from .margin_history import sic3_members


@lru_cache(maxsize=2)
def read_trends(path, modified):
    return json.loads(path.read_bytes())


def trend_sources(directory):
    path = directory / 'financial-trends.json'
    dataset = (read_trends(path, path.stat().st_mtime_ns) if path.is_file()
               else {'companies': {}, 'fiscal_years': {}})
    supplement_path = directory / 'financial-trends-supplement.json'
    supplement = (read_trends(supplement_path, supplement_path.stat().st_mtime_ns)['companies']
                  if supplement_path.is_file() else {})
    return dataset, supplement


def financial_trends(directory, financials, companies):
    dataset, supplement = trend_sources(directory)
    target = financials['target']
    gvkey = target['gvkey']
    selected = financials['selected_peers']
    sic3 = companies[gvkey]['sic3']
    sic_peers = sic3_members(companies, gvkey)
    include_outliers = financials.get('include_outliers', False)
    end_year = dataset['fiscal_years'].get(target['adsh'], int(str(target['period'])[:4]))
    years = list(range(end_year - 4, end_year + 1))
    annual = dataset['companies']

    def observation(issuer, year, metric):
        issuer, year = str(issuer), str(year)
        return (annual.get(issuer, {}).get(year, {}).get(metric)
                or supplement.get(issuer, {}).get(year, {}).get(metric))

    def median_point(ids, year, metric):
        values = {issuer: row['value'] for issuer in ids if (row := observation(issuer, year, metric)) is not None}
        if not values:
            return None
        summary = summarize_peer_values(values, include_outliers)
        return dict(value=summary['peer_median'], count=summary['peer_count'], available_count=len(values),
                    outlier_count=len(summary['outlier_peer_ids']))

    metrics = []
    for metric, label, group, _, _ in METRICS:
        if group != 'performance':
            continue
        series = [
            dict(key='target', label=target['ticker'] or target['name'],
                 points=[observation(gvkey, year, metric) for year in years]),
            dict(key='peers', label='Peer median', points=[median_point(selected, year, metric) for year in years]),
            dict(key='sic3', label=f'SIC3 {sic3} median', points=[median_point(sic_peers, year, metric) for year in years]),
        ]
        if any(any(line['points']) for line in series):
            metrics.append(dict(key=metric, label=label, series=series))
    has_outliers = any(point and point.get('outlier_count') for m in metrics for s in m['series'] for point in s['points'])
    return dict(years=years, metrics=metrics, has_outliers=has_outliers) if metrics else None
