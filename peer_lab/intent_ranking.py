"""Explicit intent selection and verified replay of frozen development rankings."""
import json

VERSION = 'azalea-intent-rankings-v1'


def question_key(target, question):
    return int(target), ' '.join(question.split()).casefold()


def select_intent_order(intent, coverage_order, top10_order):
    """Choose an explicitly declared objective; never infer it from result counts."""
    if intent == 'coverage':
        return list(coverage_order)
    if intent == 'top10':
        return list(top10_order)
    raise ValueError('Intent must be coverage or top10.')


def load_intent_rankings(path, companies, index_hashes):
    """Absent data permits live retrieval; incompatible data must fail visibly."""
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding='utf-8'))
    if data.get('version') != VERSION:
        raise ValueError('Unsupported intent-ranking version.')
    if data.get('candidate_count') != len(companies) or data.get('index_hashes') != index_hashes:
        raise ValueError('Intent rankings and current source indexes do not match.')
    result = {}
    for case in data['cases']:
        target = case['target']
        key = question_key(target, case['question'])
        if target not in companies or key in result:
            raise ValueError('Unknown or duplicate intent-ranking target/question.')
        select_intent_order(case['intent'], [], [])
        order = case['order']
        if len(order) != len(companies) - 1 or set(order) != set(companies) - {target}:
            raise ValueError('Intent ranking must contain each eligible issuer exactly once.')
        supplement = case.get('supplement_order', [])
        if len(supplement) != len(set(supplement)) or not set(supplement) <= set(order):
            raise ValueError('Invalid supplemental intent ranking.')
        result[key] = case
    return result
