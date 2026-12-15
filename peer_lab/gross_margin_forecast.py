"""Next-year gross margin benchmark using filing-date eligible peers."""
from datetime import date, timedelta
from itertools import islice
from math import isfinite
from statistics import median

from .financial_trends import trend_sources
from .margin_history import sic3_members


TOP_K = 100
PEER_WEIGHT = .25
MIN_FINANCIAL_PEERS = 2
MAX_PERIOD_GAP_DAYS = 180


def fiscal_period(profile):
    return date.fromisoformat(str(profile['period']))


def margin_facts(dataset, supplement, issuer, metric='gross_margin'):
    for source in (dataset['companies'], supplement):
        for metrics in source.get(str(issuer), {}).values():
            fact = metrics.get(metric)
            if fact and isfinite(fact['value']):
                yield fact


def margin_pair(facts, cutoff, target_period):
    public = {}
    for fact in facts:
        end = date.fromisoformat(str(fact['period']))
        published = date.fromisoformat(fact['filed'])
        if not end < published <= cutoff or end > target_period:
            continue
        if end not in public or fact['filed'] < public[end]['filed']:
            public[end] = fact
    ends = sorted(public, reverse=True)
    if len(ends) < 2 or (target_period - ends[0]).days > MAX_PERIOD_GAP_DAYS:
        return None
    if not 330 <= (ends[0] - ends[1]).days <= 400:
        return None
    return public[ends[0]], public[ends[1]]


def estimate_margin(current, rows, candidate_count):
    covered = [row for row in rows if row is not None]
    usable = len(covered)
    benchmark = median(row['change'] for row in covered) if usable >= MIN_FINANCIAL_PEERS else None
    value = current + PEER_WEIGHT * benchmark if benchmark is not None else current
    return dict(value=value, peer_median_change=benchmark, used_count=usable, candidate_count=candidate_count,
                used_baseline=benchmark is None)


def gross_margin_forecast(directory, target, profiles, companies, ranked):
    company = profiles[target]
    dataset, supplement = trend_sources(directory)
    fiscal_end = fiscal_period(company)
    filed = date.fromisoformat(company['filed'])
    year = dataset['fiscal_years'].get(company['adsh'], fiscal_end.year)
    target_facts = tuple(margin_facts(dataset, supplement, target))

    current = company['values'].get('gross_margin')
    if current is None:
        for fact in target_facts:
            if (fact.get('accession') == company['adsh'] and fact['filed'] == company['filed']
                    and fiscal_period(fact) == fiscal_end):
                current = fact['value']
                break
    if current is None or not isfinite(current):
        return dict(status='unavailable', year=year + 1,
                    message='The target filing has no usable full-year gross margin.')

    def public_by_cutoff(issuer):
        return date.fromisoformat(profiles[issuer]['filed']) <= filed

    def company_row(issuer):
        other = profiles[issuer]
        facts = list(margin_facts(dataset, supplement, issuer))
        margin = other['values'].get('gross_margin')
        if margin is not None and isfinite(margin):
            facts.append(dict(value=margin, period=fiscal_period(other).isoformat(),
                              filed=other['filed'], source_url=other['source_url'],
                              accession=other['adsh']))
        pair = margin_pair(facts, filed, fiscal_end)
        if pair is None:
            return None
        latest, previous = pair
        return dict(gvkey=issuer, ticker=other['ticker'] or other['name'],
                    current=latest, previous=previous, change=latest['value'] - previous['value'])

    top = list(islice(((issuer, score) for issuer, score in ranked()
                       if issuer != target and public_by_cutoff(issuer)), TOP_K))
    rows = [dict(row, rank=rank, score=score) for rank, (issuer, score) in enumerate(top, 1)
            if (row := company_row(issuer)) is not None]
    semantic = dict(estimate_margin(current, rows, len(top)), peers=rows)
    sic = [issuer for issuer in sic3_members(companies, target) if public_by_cutoff(issuer)]

    actuals = []
    for fact in target_facts:
        end = fiscal_period(fact)
        published = date.fromisoformat(fact['filed'])
        if 330 <= (end - fiscal_end).days <= 400 and filed < end < published:
            actuals.append(fact)
    actual = min(actuals, key=lambda fact: fact['filed'], default=None)
    period_ending = (date.fromisoformat(str(actual['period'])).strftime('%Y-%m') if actual
                     else f'{fiscal_end.year + 1}-{fiscal_end.month:02d}')
    return dict(status='ready', year=year + 1, cutoff=company['filed'], base=current,
                period_ending=period_ending,
                limit=TOP_K, weight=PEER_WEIGHT, semantic=semantic, sic3=estimate_margin(
                    current, [company_row(issuer) for issuer in sic], len(sic)),
                sic3_code=companies[target]['sic3'], actual=actual)


def reviewed_margin_forecasts(directory, target, profiles, companies, selected_peers, as_of):
    """Apply the original adjustment to the same reviewed peers as the financial panel."""
    dataset, supplement = trend_sources(directory)
    cutoff = date.fromisoformat(as_of)
    sic = [g for g in sic3_members(companies, target) if date.fromisoformat(profiles[g]['filed']) <= cutoff]
    forecasts = []
    for metric, label in (('cash_flow_margin', 'Operating cash flow margin'), ('gross_margin', 'Gross margin')):
        def facts(issuer):
            rows = list(margin_facts(dataset, supplement, issuer, metric))
            profile = profiles[issuer]
            value = profile['values'].get(metric)
            if value is not None and isfinite(value):
                rows.append(dict(value=value, period=fiscal_period(profile).isoformat(),
                                 filed=profile['filed'], source_url=profile['source_url'], accession=profile['adsh']))
            return rows

        target_facts = facts(target)
        public = [fact for fact in target_facts if fiscal_period(fact) < date.fromisoformat(fact['filed']) <= cutoff]
        unavailable = dict(status='unavailable', metric=metric, label=label, cutoff=as_of, reviewed=True)
        if not public:
            forecasts.append(dict(unavailable, message=f'No annual {label.lower()} had been reported by the D4 cutoff.'))
            continue
        base = min(public, key=lambda fact: (-fiscal_period(fact).toordinal(), fact['filed']))
        base_end = fiscal_period(base)
        next_end = base_end + timedelta(days=365)
        actual = min((fact for fact in target_facts
                      if 330 <= (fiscal_period(fact)-base_end).days <= 400
                      and cutoff < fiscal_period(fact) < date.fromisoformat(fact['filed'])),
                     key=lambda fact: fact['filed'], default=None)
        if not actual and next_end <= cutoff:
            forecasts.append(dict(unavailable, message='No consecutive annual period ending after the D4 cutoff is available.'))
            continue

        def peer_row(issuer):
            pair = margin_pair(facts(issuer), cutoff, base_end)
            if pair is None:
                return None
            latest, previous = pair
            return dict(gvkey=issuer, ticker=profiles[issuer]['ticker'] or profiles[issuer]['name'],
                        current=latest, previous=previous, change=latest['value']-previous['value'])

        rows = [dict(row, rank=rank) for rank, issuer in enumerate(selected_peers, 1)
                if (row := peer_row(issuer)) is not None]
        current = base['value']
        end = fiscal_period(actual) if actual else next_end
        forecasts.append(dict(status='ready', metric=metric, label=label, reviewed=True, cutoff=as_of,
                              base=current, base_filing=base, period_ending=end.strftime('%Y-%m'),
                              weight=PEER_WEIGHT, semantic=dict(estimate_margin(current, rows, len(selected_peers)), peers=rows),
                              sic3=estimate_margin(current, [peer_row(g) for g in sic], len(sic)),
                              sic3_code=companies[target]['sic3'], actual=actual))
    return forecasts
