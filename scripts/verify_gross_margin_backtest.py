"""Audit the filing dates, forecasts and matched errors in a D4 backtest."""
import argparse
from datetime import date
import json
from math import fsum, isclose
from pathlib import Path
from statistics import mean, median

from peer_lab.engine import digest
from peer_lab.gross_margin_forecast import MAX_PERIOD_GAP_DAYS, MIN_FINANCIAL_PEERS, PEER_WEIGHT, TOP_K


def require(condition, context):
    if not condition:
        raise ValueError(context)


def audit_forecast(row, case, filings):
    label = f"{row['ticker']} {row['cutoff']}"
    cutoff = row['cutoff']
    require(cutoff == case['cutoff'] and row['actual'] == case['actual'], f'{label}: unexpected cutoff or actual')
    require(row['base'] == case['baseline'] and row['actual']['filed'] > cutoff, f'{label}: invalid baseline or actual date')
    require(row['weight'] == PEER_WEIGHT and row['limit'] == TOP_K, f'{label}: unexpected forecast settings')
    require(row['sic3'] == case['sic3'], f'{label}: SIC3 differs from the filing-date cohort')

    candidates = {filings[a]['gvkey']:filings[a] for a in case['text_accessions']}
    peer_rows = row['semantic']['peers']
    issuer_ids = {p['gvkey'] for p in peer_rows}
    ranks = [p['rank'] for p in peer_rows]
    require(len(issuer_ids) == len(peer_rows) and row['target'] not in issuer_ids, f'{label}: duplicate or target peer')
    require(ranks == sorted(set(ranks)) and all(1 <= r <= TOP_K for r in ranks), f'{label}: invalid peer ranks')
    target_period = date.fromisoformat(filings[case['accession']]['period'])
    changes = []
    for peer in peer_rows:
        filing = candidates.get(peer['gvkey'])
        require(filing and filing['filed'] <= cutoff, f"{label}: peer {peer['gvkey']} was ineligible for text ranking")
        current, prior = peer['current'], peer['previous']
        latest_end, prior_end = (date.fromisoformat(p['period']) for p in (current,prior))
        require(prior['filed'] <= cutoff and current['filed'] <= cutoff, f'{label}: peer financials after cutoff')
        require(330 <= (latest_end-prior_end).days <= 400, f'{label}: peer financials are not consecutive')
        require(0 <= (target_period-latest_end).days <= MAX_PERIOD_GAP_DAYS, f'{label}: peer financials outside period window')
        change = current['value'] - prior['value']
        require(isclose(peer['change'],change,abs_tol=1e-12), f'{label}: incorrect peer change')
        changes.append(change)
    semantic = row['semantic']
    expected = median(changes) if len(changes) >= MIN_FINANCIAL_PEERS else None
    require(semantic['peer_median_change'] == expected and semantic['used_count'] == len(changes),
            f'{label}: incorrect Azalea aggregation')

    errors = {'baseline':abs(row['base'] - row['actual']['value'])}
    for method in ('semantic','sic3'):
        adjusted = row[method]
        change = adjusted['peer_median_change']
        predicted = row['base'] if change is None else row['base'] + PEER_WEIGHT * change
        require(isclose(adjusted['value'],predicted,abs_tol=1e-12), f'{label}: incorrect {method} prediction')
        if change is not None:
            errors[method] = abs(predicted - row['actual']['value'])
    require(errors == row['absolute_errors'], f'{label}: incorrect absolute errors')


def azalea_aggregation_errors(rows):
    covered = [row for row in rows if 'semantic' in row['absolute_errors']]
    if not covered:
        return {'count': 0, 'mae': {}}

    mean_errors = []
    for row in covered:
        average_change = mean(peer['change'] for peer in row['semantic']['peers'])
        prediction = row['base'] + row['weight'] * average_change
        mean_errors.append(abs(prediction - row['actual']['value']))
    return {'count': len(covered), 'mae': {
        'baseline': mean(row['absolute_errors']['baseline'] for row in covered),
        'median': mean(row['absolute_errors']['semantic'] for row in covered),
        'mean': mean(mean_errors),
    }}


def compare_peer_forecasts(rows):
    if not rows:
        return {'count': 0, 'mae_pp': {}, 'azalea_error_reduction_pp': None}

    errors = [row['absolute_errors'] for row in rows]
    deltas = [row['sic3'] - row['semantic'] for row in errors]
    mae = {method: 100 * mean(row[method] for row in errors) for method in ('sic3', 'semantic', 'baseline')}
    azalea_wins = sum(delta > 1e-12 for delta in deltas)
    sic3_wins = sum(delta < -1e-12 for delta in deltas)
    return {'count': len(rows), 'mae_pp': mae, 'azalea_error_reduction_pp': 100 * mean(deltas),
            'azalea_wins': azalea_wins, 'sic3_wins': sic3_wins, 'ties': len(rows) - azalea_wins - sic3_wins}


def verify(cohorts_path, report_path):
    plan = json.loads(cohorts_path.read_bytes())
    report = json.loads(report_path.read_bytes())
    require(report['inputs']['cohorts'] == digest(cohorts_path), 'Checkpoint uses a different filing cohort')
    cases = {row['accession']:row for row in plan['cohorts']}
    finished = [r for r in report['rows'] if 'absolute_errors' in r]
    for row in finished:
        audit_forecast(row,cases[row['accession']],plan['filings'])
    methods = ('baseline','semantic','sic3')
    matched = [r for r in finished if all(m in r['absolute_errors'] for m in methods)]
    coverage = {m:sum(m in row['absolute_errors'] for row in finished) for m in methods}
    if 'matched_count' in report:
        require(set(cases) == {r['accession'] for r in report['rows']}
                and len(cases) == len(report['rows']), 'Final result is missing or repeats filing cohorts')
        require(all(r['status'] != 'pending_vectors' for r in report['rows']),
                'Final result still contains unscored filing cohorts')
        require(len(matched) == report['matched_count'], 'Incorrect matched sample count')
        require(report['coverage'] == coverage, 'Incorrect method coverage')
        if matched:
            require(all(isclose(report['mae'][m],fsum(r['absolute_errors'][m] for r in matched)/len(matched),abs_tol=1e-12)
                        for m in methods), 'Incorrect matched mean absolute errors')
    return {'valid_forecasts':len(finished),'three_way_matches':len(matched),
            'report_complete':'matched_count' in report,
            'eligible_cases':sum(c.get('actual') is not None and 'baseline' in c for c in cases.values()),
            'coverage':coverage, 'azalea_vs_sic3':compare_peer_forecasts(matched),
            'azalea_aggregation':azalea_aggregation_errors(finished),
            'azalea_aggregation_matched':azalea_aggregation_errors(matched)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cohorts', type=Path)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.cohorts,args.report)))
