"""Exchange accession-matched features and offline forecasts with a model runner."""
from datetime import date
from functools import lru_cache
import json
from pathlib import Path

from .financials import CREDIT_CORE_KEYS, METRICS, VERSION


SCHEMA_VERSION = 1
FEATURE_DEFINITIONS = {
    key: dict(key=key, label=label, unit=unit, formula=formula)
    for key, label, _, unit, formula in METRICS if key in CREDIT_CORE_KEYS
}


def selected_companies(financials):
    selected = set(financials['selected_peers'])
    return [financials['target'], *(p for p in financials['peers'] if p['gvkey'] in selected)]


def model_inputs(financials):
    inputs = []
    for company in selected_companies(financials):
        inputs.append(dict(
            cik=company.get('cik'), accession=company['adsh'], ticker=company.get('ticker'),
            as_of=company['filed'], fiscal_period_end=company['period'],
            features={key: company['values'].get(key) for key in CREDIT_CORE_KEYS},
        ))
    return dict(schema_version=SCHEMA_VERSION, feature_basis=VERSION,
                feature_definitions=[FEATURE_DEFINITIONS[key] for key in CREDIT_CORE_KEYS],
                inputs=inputs)


def iso_date(value):
    if not isinstance(value, str):
        raise ValueError('Expected an ISO calendar date.')
    result = date.fromisoformat(value)
    if result.isoformat() != value:
        raise ValueError('Expected an ISO calendar date.')
    return result


@lru_cache(maxsize=2)
def read_predictions(path, modified_ns, size):
    payload = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(payload, dict) or payload.get('schema_version') != SCHEMA_VERSION:
        raise ValueError('Unsupported prediction schema.')
    if payload.get('feature_basis') != VERSION:
        raise ValueError('Prediction features use a different financial basis.')
    model = payload.get('model')
    fields = ('name', 'version', 'event', 'population', 'trained_through')
    if not isinstance(model, dict) or any(not isinstance(model.get(k), str) or not model[k].strip() for k in fields):
        raise ValueError('Incomplete model metadata.')
    horizon = model.get('horizon_months')
    if type(horizon) is not int or horizon < 1:
        raise ValueError('Expected a positive horizon in months.')
    cutoff = iso_date(model['trained_through'])
    rows = payload.get('predictions')
    if not isinstance(rows, list):
        raise ValueError('Expected a list of predictions.')
    predictions = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('accession'), str) or not row['accession']:
            raise ValueError('Expected a filing accession.')
        as_of = iso_date(row.get('as_of'))
        probability = row.get('probability')
        identity = (row['accession'], row['as_of'])
        if as_of < cutoff or identity in predictions:
            raise ValueError('Prediction precedes training cutoff or repeats a filing.')
        if type(probability) not in (float, int) or not 0 <= probability <= 1:
            raise ValueError('Expected a probability between zero and one.')
        predictions[identity] = probability
    return {**{key: model[key] for key in fields}, 'horizon_months': horizon}, predictions


def prediction_view(financials, configured_path):
    if not configured_path:
        return {'status': 'unconfigured'}
    try:
        path = Path(configured_path)
        stat = path.stat()
        model, predictions = read_predictions(path, stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError):
        return {'status': 'invalid'}
    observations = []
    for company in selected_companies(financials):
        key = (company['adsh'], company['filed'])
        if key in predictions:
            observations.append(dict(ticker=company.get('ticker') or company['name'],
                                     as_of=key[1], probability=predictions[key]))
    return dict(status='ready' if observations else 'no_matching_predictions',
                model=model, predictions=observations)
