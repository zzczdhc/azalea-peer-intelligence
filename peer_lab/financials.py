"""Descriptive, accession-matched financial comparisons for accepted chat peers.

Reads the existing local SEC quarterly archives; never calls a model or changes
retrieval results. Missing fields are handled per metric, not per company.
"""
import argparse
from collections import defaultdict
import csv
from datetime import datetime
import io
import json
import math
from pathlib import Path
import re
import statistics
import threading
import zipfile

from .server import write_json


VERSION = 'peer-financials-v5-credit-benchmarks'
EQUITY_TAGS = ('StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest', 'StockholdersEquity')
BALANCE_TOTAL = 'LiabilitiesAndStockholdersEquity'
FIELDS = {
    'revenue': ['RevenueFromContractWithCustomerExcludingAssessedTax',
                'RevenueFromContractWithCustomerIncludingAssessedTax', 'Revenues', 'SalesRevenueNet'],
    'interest_income': ['InterestIncomeOperating', 'InterestIncomeDebtSecuritiesOperating',
                        'InterestIncomeSecuritiesMortgageBacked'],
    'net_interest_income': ['InterestIncomeExpenseNet'],
    'net_income': ['NetIncomeLoss', 'ProfitLoss'],
    'gross_profit': ['GrossProfit'],
    'cost_of_revenue': ['CostOfRevenue', 'CostOfGoodsAndServicesSold'],
    'operating_income': ['OperatingIncomeLoss'],
    'operating_cash_flow': ['NetCashProvidedByUsedInOperatingActivities'],
    'research_development': ['ResearchAndDevelopmentExpense'],
    'sales_marketing': ['SellingAndMarketingExpense'],
    'assets': ['Assets'], 'liabilities': ['Liabilities'],
    'current_assets': ['AssetsCurrent'], 'current_liabilities': ['LiabilitiesCurrent'],
    'noncurrent_assets': ['AssetsNoncurrent'],
    'noncurrent_liabilities': ['LiabilitiesNoncurrent'],
    'cash_and_equivalents': ['CashAndCashEquivalentsAtCarryingValue'],
    'net_ppe': ['PropertyPlantAndEquipmentNet'],
    'depreciation_amortization': ['DepreciationDepletionAndAmortization', 'DepreciationAndAmortization'],
    'interest_expense': ['InterestExpense', 'InterestAndDebtExpense'],
}
STOCK_FIELDS = {'assets', 'liabilities', 'current_assets', 'current_liabilities',
                'noncurrent_assets', 'noncurrent_liabilities', 'cash_and_equivalents', 'net_ppe'}
STATEMENT_LABELS = {
    'IS': {
        'revenue': ('revenue', 'revenues', 'total revenue', 'total revenues', 'net revenue', 'net revenues',
                    'net sales', 'total net sales', 'total operating revenue', 'total operating revenues'),
        'gross_profit': ('gross profit', 'gross profit loss', 'gross loss profit'),
        'cost_of_revenue': ('cost of revenue', 'cost of revenues', 'total cost of revenues', 'cost of sales',
                            'total cost of sales', 'cost of goods sold', 'cost of goods and services sold'),
        'operating_income': ('operating income', 'operating income loss', 'operating loss income', 'operating profit',
                             'operating profit loss', 'income from operations', 'income loss from operations',
                             'loss income from operations', 'earnings from operations'),
        'net_income': ('net income', 'net income loss', 'net loss income'),
        'research_development': ('research and development', 'research and development expense',
                                 'research and development expenses', 'research and development costs', 'r d expense'),
        'sales_marketing': ('selling and marketing', 'sales and marketing', 'selling and marketing expense',
                            'selling and marketing expenses', 'sales and marketing expense', 'sales and marketing expenses'),
        'interest_income': ('interest income', 'total interest income'),
        'net_interest_income': ('net interest income', 'net interest income expense', 'net interest expense income'),
    },
    'BS': {
        'assets': ('total assets',), 'liabilities': ('total liabilities',),
        'current_assets': ('total current assets',), 'current_liabilities': ('total current liabilities',),
        'noncurrent_assets': ('total noncurrent assets', 'total non current assets'),
        'noncurrent_liabilities': ('total noncurrent liabilities', 'total non current liabilities'),
    },
    'CF': {
        'operating_cash_flow': ('net cash from operating activities', 'net cash flows from operating activities',
                                'net cash provided by operating activities', 'net cash provided by used in operating activities',
                                'net cash used in provided by operating activities'),
    },
}
DISPLAY_FIELDS = {(stmt, label): key for stmt, fields in STATEMENT_LABELS.items()
                  for key, labels in fields.items() for label in labels}
EQUIVALENT_STANDARD_TAGS = {
    'revenue': {'RegulatedAndUnregulatedOperatingRevenue'},
    'interest_income': {'InvestmentIncomeInterest', 'InterestIncomeNonOperating'},
    'noncurrent_assets': {'NoncurrentAssets'},
}
STATEMENT_ANCHORS = {
    'BS': ({'Assets'}, {BALANCE_TOTAL}),
    'IS': ({'NetIncomeLoss', 'ProfitLoss'}, {'OperatingIncomeLoss', 'EarningsPerShareBasic',
                                           'EarningsPerShareDiluted', *FIELDS['revenue']}),
    'CF': ({'NetCashProvidedByUsedInInvestingActivities'}, {'NetCashProvidedByUsedInFinancingActivities'}),
}
METRICS = [
    ('revenue_growth', 'Revenue growth', 'performance', 'percent', 'Revenue / prior annual revenue − 1'),
    ('gross_margin', 'Gross margin', 'performance', 'percent', 'Gross profit / revenue'),
    ('operating_margin', 'Operating margin', 'performance', 'percent', 'Operating income / revenue'),
    ('net_margin', 'Net margin', 'performance', 'percent', 'Net income / revenue'),
    ('cash_flow_margin', 'Operating cash flow / revenue', 'performance', 'percent', 'Operating cash flow / revenue'),
    ('rd_ratio', 'R&D / revenue', 'expenses', 'percent', 'Research and development expense / revenue'),
    ('sales_ratio', 'Sales & marketing / revenue', 'expenses', 'percent', 'Selling and marketing expense / revenue'),
    ('liabilities_ratio', 'Liabilities / assets', 'balance', 'percent', 'Total liabilities / total assets; includes non-debt liabilities'),
    ('current_ratio', 'Current ratio', 'balance', 'multiple', 'Current assets / current liabilities'),
    ('asset_turnover', 'Asset turnover', 'balance', 'multiple', 'Annual revenue / average beginning and ending total assets'),
    ('roa', 'Return on assets', 'balance', 'percent', 'Annual net income / average beginning and ending total assets'),
    ('interest_income_growth', 'Reported interest income growth', 'financial_income', 'percent',
     'Reported annual interest income / prior annual amount with the same XBRL tag − 1'),
    ('net_interest_income_growth', 'Net interest income growth', 'financial_income', 'percent',
     'Annual net interest income / prior annual amount with the same XBRL tag − 1; this is not net interest margin'),
    ('profit_to_assets', 'Net income / closing assets', 'credit', 'percent', 'Annual net income / year-end total assets'),
    ('ebit_to_assets', 'Operating income / closing assets', 'credit', 'percent', 'Annual operating income / year-end total assets'),
    ('operating_cash_flow_to_assets', 'Operating cash flow / assets', 'credit', 'percent', 'Annual operating cash flow / year-end total assets'),
    ('operating_cash_flow_to_liabilities', 'Operating cash flow / liabilities', 'credit', 'percent', 'Annual operating cash flow / year-end total liabilities'),
    ('ebitda_to_interest_expense', 'Operating EBITDA / interest expense', 'credit', 'multiple',
     '(Operating income + reported consolidated depreciation and amortization) / positive reported interest expense'),
    ('working_capital_to_assets', 'Net working capital / assets', 'credit', 'percent',
     '(Current assets − current liabilities) / year-end total assets'),
    ('cash_ratio', 'Cash / current liabilities', 'credit', 'multiple', 'Cash and cash equivalents / current liabilities'),
    ('tangible_fixed_assets_to_assets', 'Net PP&E / assets', 'credit', 'percent', 'Net property, plant and equipment / year-end total assets'),
    ('log_assets', 'Log total assets', 'credit', 'number', 'Natural logarithm of year-end total assets in USD'),
]

CREDIT_GROUPS = {
    'Profitability': ('profit_to_assets', 'ebit_to_assets', 'operating_cash_flow_to_assets', 'roa'),
    'Leverage': ('liabilities_ratio',),
    'Debt Coverage': ('operating_cash_flow_to_liabilities', 'ebitda_to_interest_expense'),
    'Liquidity': ('working_capital_to_assets', 'cash_ratio', 'current_ratio'),
    'Growth': ('revenue_growth',),
    'Activity': ('tangible_fixed_assets_to_assets',),
    'Size': ('log_assets',),
}
CREDIT_CORE_KEYS = tuple(key for group, keys in CREDIT_GROUPS.items() if group != 'Growth' for key in keys)


def selected_fact(facts, tags, end, qtrs):
    for tag in tags:
        values = facts.get((tag, end, qtrs), set())
        if len(values) > 1:
            return None  # Do not hide ambiguity by switching to another tag.
        if len(values) == 1:
            return dict(value=next(iter(values)), tag=tag, period=end, qtrs=qtrs)
    return None


def comparative_period(end, dates):
    end_date = datetime.strptime(end, '%Y%m%d')
    candidates = []
    for date in dates:
        gap = (end_date - datetime.strptime(date, '%Y%m%d')).days
        if 330 <= gap <= 400:
            candidates.append((abs(gap - 365), date))
    return min(candidates)[1] if candidates else None


def prior_fact(facts, tag, end, qtrs, earlier=None):
    date = comparative_period(end, (date for fact_tag, date, quarters in facts
                                    if fact_tag == tag and quarters == qtrs))
    return selected_fact(facts, [tag], date, qtrs) if date else earlier


def filing_field(facts, tags, aliases, end, qtrs):
    if any(facts.get((tag, end, qtrs)) for tag in tags):
        return selected_fact(facts, tags, end, qtrs)
    reported = [tag for tag in aliases if facts.get((tag, end, qtrs))]
    if len(reported) != 1:
        return None
    value = selected_fact(facts, reported, end, qtrs)
    if value:
        value['matched_statement_label'] = aliases[reported[0]]
    return value


def balance_sheet_equity_tag(reports):
    """Identify the equity subtotal that closes a consolidated balance sheet."""
    primary = [sorted(rows) for rows in reports.values()
               if {'Assets', BALANCE_TOTAL} <= {tag for _, tag, _ in rows}]
    if len(primary) != 1 or len(primary[0]) < 3:
        return None
    rows = primary[0]
    equity = rows[-2][1]
    if rows[-1][1] != BALANCE_TOTAL or equity not in EQUITY_TAGS:
        return None
    # Equity outside the final subtotal must not be counted as liabilities.
    for _, tag, label in rows:
        words = ''.join(c for c in (tag + label).lower() if c.isalpha())
        if any(term in words for term in ('redeemable', 'temporaryequity', 'mezzanine')):
            return None
        if equity == 'StockholdersEquity' and any(term in words for term in ('noncontrolling', 'minorityinterest')):
            return None
    return equity


def company_financials(company, facts, equity_tag=None, aliases=None, previous=None):
    end = str(company['period'])
    aliases = aliases or {}
    previous = previous or {}
    fields = {key: filing_field(facts, tags, aliases.get(key, {}), end, 0 if key in STOCK_FIELDS else 4)
              for key, tags in FIELDS.items()}
    def has_reported(key):
        tags = (*FIELDS[key], *aliases.get(key, {}))
        return any(facts.get((tag, end, 0 if key in STOCK_FIELDS else 4)) for tag in tags)

    assets = fields['assets']
    if not has_reported('liabilities') and fields['current_liabilities'] and fields['noncurrent_liabilities']:
        fields['liabilities'] = dict(value=fields['current_liabilities']['value'] + fields['noncurrent_liabilities']['value'],
                                    tag='LiabilitiesCurrent + LiabilitiesNoncurrent', period=end, qtrs=0, derived=True)
    if not has_reported('liabilities') and fields['liabilities'] is None and assets and equity_tag:
        equity = selected_fact(facts, [equity_tag], end, 0)
        balance_total = selected_fact(facts, [BALANCE_TOTAL], end, 0)
        if equity and balance_total and assets['value'] == balance_total['value']:
            liabilities = assets['value'] - equity['value']
            known_liabilities = [fields[k]['value'] for k in ('current_liabilities', 'noncurrent_liabilities') if fields[k]]
            if assets['value'] > 0 and liabilities >= 0 and liabilities >= sum(known_liabilities):
                fields['stockholders_equity'] = equity
                fields['liabilities'] = dict(value=liabilities, tag=f'Assets − {equity_tag}', period=end, qtrs=0, derived=True)
    for key, total_key, remainder_key in (('current_assets', 'assets', 'noncurrent_assets'),
                                         ('current_liabilities', 'liabilities', 'noncurrent_liabilities')):
        total, remainder = fields[total_key], fields[remainder_key]
        if (not has_reported(key) and total and remainder
                and total['value'] >= remainder['value'] >= 0):
            fields[key] = dict(value=total['value'] - remainder['value'],
                               tag=f'{total["tag"]} − {remainder["tag"]}', period=end, qtrs=0, derived=True)
    cost = fields['cost_of_revenue']
    gross = fields['gross_profit']
    if not has_reported('revenue') and gross and cost and cost['value'] >= 0 and gross['value'] + cost['value'] >= 0:
        fields['revenue'] = dict(value=gross['value']+cost['value'], tag=f'{gross["tag"]} + {cost["tag"]}',
                                 period=end, qtrs=4, derived=True)
    if not has_reported('gross_profit') and fields['revenue'] and cost:
        fields['gross_profit'] = dict(value=fields['revenue']['value'] - fields['cost_of_revenue']['value'],
                                     tag=fields['revenue']['tag'] + ' − ' + fields['cost_of_revenue']['tag'],
                                     period=end, qtrs=4, derived=True)
    revenue = fields['revenue']
    fields['prior_revenue'] = prior_fact(facts, revenue['tag'], end, 4, previous.get('revenue')) if revenue else None
    if revenue and revenue.get('derived'):
        prior_gross = prior_fact(facts, gross['tag'], end, 4)
        prior_cost = prior_fact(facts, cost['tag'], end, 4)
        if prior_gross and prior_cost and prior_gross['period'] == prior_cost['period'] and prior_cost['value'] >= 0:
            fields['prior_revenue'] = dict(value=prior_gross['value']+prior_cost['value'], tag=revenue['tag'],
                                           period=prior_gross['period'], qtrs=4, derived=True)
    for key in ('interest_income', 'net_interest_income'):
        current = fields[key]
        fields['prior_' + key] = prior_fact(facts, current['tag'], end, 4, previous.get(key)) if current else None
    fields['prior_assets'] = prior_fact(facts, assets['tag'], end, 0, previous.get('assets')) if assets else None
    previous_assets = fields['prior_assets']
    if assets and previous_assets and assets['value'] > 0 and previous_assets['value'] > 0:
        fields['average_assets'] = dict(value=(assets['value'] + previous_assets['value']) / 2,
            tag='Average of Assets', period=end, prior_period=previous_assets['period'], qtrs=0)
    else:
        fields['average_assets'] = None

    for key, first, second, subtract in (
        ('working_capital', 'current_assets', 'current_liabilities', True),
        ('operating_ebitda', 'operating_income', 'depreciation_amortization', False),
    ):
        a, b = fields[first], fields[second]
        fields[key] = None
        if a and b and b['value'] >= 0 and (not subtract or a['value'] >= 0):
            operator = '−' if subtract else '+'
            fields[key] = dict(value=a['value'] - b['value'] if subtract else a['value'] + b['value'],
                               tag=f'{a["tag"]} {operator} {b["tag"]}', period=end,
                               qtrs=a['qtrs'], derived=True)

    def ratio(numerator, denominator):
        a, b = fields.get(numerator), fields.get(denominator)
        if a is None or b is None or b['value'] <= 0:
            return None
        if numerator in ('assets', 'current_assets', 'liabilities', 'cash_and_equivalents', 'net_ppe') and a['value'] < 0:
            return None
        value = a['value'] / b['value']
        return value if math.isfinite(value) else None

    inputs = {
        'revenue_growth': ('revenue', 'prior_revenue'),
        'gross_margin': ('gross_profit', 'revenue'),
        'operating_margin': ('operating_income', 'revenue'),
        'net_margin': ('net_income', 'revenue'),
        'cash_flow_margin': ('operating_cash_flow', 'revenue'),
        'rd_ratio': ('research_development', 'revenue'),
        'sales_ratio': ('sales_marketing', 'revenue'),
        'liabilities_ratio': ('liabilities', 'assets'),
        'current_ratio': ('current_assets', 'current_liabilities'),
        'asset_turnover': ('revenue', 'average_assets'),
        'roa': ('net_income', 'average_assets'),
        'interest_income_growth': ('interest_income', 'prior_interest_income'),
        'net_interest_income_growth': ('net_interest_income', 'prior_net_interest_income'),
        'profit_to_assets': ('net_income', 'assets'),
        'ebit_to_assets': ('operating_income', 'assets'),
        'operating_cash_flow_to_assets': ('operating_cash_flow', 'assets'),
        'operating_cash_flow_to_liabilities': ('operating_cash_flow', 'liabilities'),
        'ebitda_to_interest_expense': ('operating_ebitda', 'interest_expense'),
        'working_capital_to_assets': ('working_capital', 'assets'),
        'cash_ratio': ('cash_and_equivalents', 'current_liabilities'),
        'tangible_fixed_assets_to_assets': ('net_ppe', 'assets'),
        'log_assets': (None, 'assets'),
    }
    values, availability = {}, {}
    for metric, (numerator, denominator) in inputs.items():
        if numerator is None:
            value = math.log(assets['value']) if assets and assets['value'] > 0 else None
        else:
            value = ratio(numerator, denominator)
        values[metric] = value - 1 if value is not None and metric.endswith('_growth') else value
        missing = [key for key in (numerator, denominator) if key is not None and fields.get(key) is None]
        if value is not None:
            availability[metric] = dict(status='available', reason='', missing_fields=[])
            calculations = [fields[key]['tag'] for key in (numerator, denominator) if key is not None and fields[key].get('derived')]
            if calculations:
                availability[metric]['derivations'] = calculations
        elif missing:
            # Identify conflicting mapped facts rather than presenting them as absent.
            conflicts = []
            for key in missing:
                for tag in (*FIELDS.get(key, ()), *aliases.get(key, {})):
                    observations = facts.get((tag, end, 0 if key in STOCK_FIELDS else 4), set())
                    if observations:
                        if len(observations) > 1: conflicts.append(key)
                        break
            status = 'conflicting_input' if conflicts else 'missing_input'
            reason = ('Conflicting mapped amounts: ' if conflicts else 'Required mapped fields unavailable: ') + ', '.join(key.replace('_', ' ') for key in (conflicts or missing)) + '.'
            if 'revenue' in missing and (fields['interest_income'] or fields['net_interest_income']):
                reason = 'No mapped Revenue figure. Interest-income figures are shown separately; they are not substituted for Revenue.'
            availability[metric] = dict(status=status, reason=reason, missing_fields=missing)
        else:
            availability[metric] = dict(status='invalid_denominator',
                reason=f'A positive {denominator.replace("_", " ")} is required for this calculation.', missing_fields=[])

    return {**{key: company.get(key) for key in ('gvkey', 'cik', 'name', 'ticker', 'adsh', 'filed', 'period', 'source_url')},
            'fields': fields, 'values': values, 'availability': availability}


def extreme_peer_ids(values):
    if len(values) < 4:
        return set()
    center = statistics.median(values.values())
    distances = {gvkey: abs(value - center) for gvkey, value in values.items()}
    mad = statistics.median(distances.values())
    if mad == 0:
        return set()
    flagged = {gvkey for gvkey, distance in distances.items() if 0.67448975 * distance > 3.5 * mad}
    return flagged if len(values) - len(flagged) >= 3 else set()


def summarize_peer_values(values, include_outliers=False):
    raw_median = statistics.median(values.values()) if values else None
    outliers = extreme_peer_ids(values)
    included = [value for gvkey, value in values.items() if include_outliers or gvkey not in outliers]
    return dict(peer_median=statistics.median(included) if included else None,
                peer_count=len(included), raw_peer_median=raw_median,
                outlier_peer_ids=sorted(outliers))


def summarize_peer_metric(peers, selected, key, include_outliers=False):
    values = {p['gvkey']: value for p in peers
              if p['gvkey'] in selected and (value := p['values'].get(key)) is not None}
    return summarize_peer_values(values, include_outliers)


def compare_financials(target, peers, selected=None, *, include_outliers=False):
    peers = list({p['gvkey']: p for p in peers if p['gvkey'] != target['gvkey']}.values())
    allowed = {p['gvkey'] for p in peers}
    selected = allowed if selected is None else set(selected)
    if not selected <= allowed:
        raise ValueError('Financial benchmarks may only include accepted peers from this result.')
    has_interest = any(target['fields'].get(key) is not None for key in ('interest_income', 'net_interest_income'))
    rows = []
    for key, label, group, unit, formula in METRICS:
        if group == 'financial_income' and not has_interest:
            continue
        summary = summarize_peer_metric(peers, selected, key, include_outliers)
        median = summary['peer_median']
        value = target['values'].get(key)
        rows.append(dict(key=key, label=label, group=group, unit=unit, formula=formula, target=value,
                         gap=value - median if value is not None and median is not None else None,
                         target_status=target.get('availability', {}).get(key, {}).get('status'),
                         target_reason=target.get('availability', {}).get(key, {}).get('reason', ''), **summary))
    return dict(version=VERSION, target=target, peers=peers, selected_peers=sorted(selected), metrics=rows,
        credit_groups=CREDIT_GROUPS,
        include_outliers=include_outliers,
        scope='Consolidated company financials. A match to one business does not establish comparability of the whole company.',
        preferred_group='financial_income' if has_interest and target['fields'].get('revenue') is None else None,
        income_basis_note=('Reported interest income and net interest income are separate measures, not Revenue. Growth uses the same reported XBRL tag across years; the scope of interest income can differ across issuers. Net interest income growth is not net interest margin.' if has_interest else ''),
        cohort='Annual reports filed in 2023. Fiscal year ends vary; this is a descriptive comparison, not a point-in-time backtest.',
        missing_rule='Missing, conflicting or invalid-denominator values are unavailable, never zero. Each metric uses its own available peers.')


def archive_rows(archive, table):
    with archive.open(table + '.txt') as file:
        yield from csv.DictReader(io.TextIOWrapper(file, encoding='utf-8-sig'), delimiter='\t')


def fact_tag(row):
    return row['tag'] if row['version'].startswith('us-gaap/') else row['version'] + ':' + row['tag']


def statement_aliases(reports):
    aliases = defaultdict(dict)
    for stmt, anchors in STATEMENT_ANCHORS.items():
        primary = [rows for (kind, _), rows in reports.items() if kind == stmt
                   and all({row['tag'] for row in rows} & group for group in anchors)]
        if len(primary) != 1:
            continue
        tags = {row['tag'].lower() for row in primary[0]}
        acquired_research = any('acquiredinprocess' in tag and 'excludingacquired' not in tag for tag in tags)
        for row in primary[0]:
            label, raw_tag = row['plabel'], row['tag']
            key = DISPLAY_FIELDS.get((stmt, ' '.join(re.findall(r'[a-z]+', label.lower()))))
            if not key or row['inpth'] != '0' or row['negating'] != '0':
                continue
            tag = fact_tag(row)
            if tag == raw_tag:
                equivalent = raw_tag in EQUIVALENT_STANDARD_TAGS.get(key, ())
                standalone_rd = (key == 'research_development' and not acquired_research
                                 and raw_tag == 'ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost')
                if not equivalent and not standalone_rd:
                    continue
            elif any(term in raw_tag.lower() for term in ('excluding', 'adjusted', 'continuingoperations', 'proforma', 'segment')):
                continue
            aliases[key][tag] = label
    return aliases


def add_numeric_fact(rows, facts, allowed):
    for row in rows:
        adsh = row['adsh']
        if adsh not in allowed or row['uom'] != 'USD' or row.get('segments') or row.get('coreg'):
            continue
        tag = fact_tag(row)
        if tag not in allowed[adsh]:
            continue
        try:
            quarters, value = int(row['qtrs']), float(row['value'])
        except (ValueError, TypeError):
            continue
        if quarters in (0, 4) and math.isfinite(value):
            facts[adsh][tag, row['ddate'], quarters].add(value)


def previous_filing_facts(paths, companies, facts, profiles):
    if not paths:
        return {}
    needs = {}
    by_cik = {}
    for g, company in companies.items():
        fields = profiles[g]['fields']
        for key in ('revenue', 'assets', 'interest_income', 'net_interest_income'):
            current = fields[key]
            if not current or fields['prior_' + key] or current.get('derived') or ':' in current['tag']:
                continue
            options = facts[company['adsh']]
            dates = (date for tag, date, quarters in options if tag == current['tag'] and quarters == current['qtrs'])
            if not comparative_period(current['period'], dates):
                needs.setdefault(g, {})[key] = current
                by_cik[str(int(company['cik']))] = g
    if not needs:
        return {}

    filings = defaultdict(list)
    prior_facts = defaultdict(lambda: defaultdict(set))
    for path in paths:
        with zipfile.ZipFile(path) as archive:
            allowed = {}
            for row in archive_rows(archive, 'sub'):
                g = by_cik.get(row['cik'].lstrip('0'))
                if g is None or row['form'] not in ('10-K', '20-F', '40-F'):
                    continue
                company = companies[g]
                if (row['filed'] >= company['filed'].replace('-', '') or not row['period']
                        or not comparative_period(str(company['period']), [row['period']])):
                    continue
                filings[g].append((row['period'], row['filed'], row['adsh']))
                allowed[row['adsh']] = {current['tag'] for current in needs[g].values()}
            if allowed:
                add_numeric_fact(archive_rows(archive, 'num'), prior_facts, allowed)

    previous = {}
    for g, candidates in filings.items():
        period = comparative_period(str(companies[g]['period']), (p for p, _, _ in candidates))
        _, filed, adsh = max(item for item in candidates if item[0] == period)
        for key, current in needs[g].items():
            amount = selected_fact(prior_facts[adsh], [current['tag']], period, current['qtrs'])
            if amount:
                amount.update(source_accession=adsh, source_filed=datetime.strptime(filed, '%Y%m%d').date().isoformat())
                previous.setdefault(g, {})[key] = amount
    return previous


class FinancialBenchmarks:
    def __init__(self, engine, cache_dir):
        self.engine = engine
        self.source = engine.eval_root / 'sic-source'
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.profiles = None

    def load(self):
        with self.lock:
            if self.profiles is not None:
                return
            paths = [self.source / f'2023q{q}.zip' for q in range(1, 5)]
            if any(not p.is_file() for p in paths):
                raise FileNotFoundError('Local SEC financial archives are unavailable.')
            previous_paths = sorted(self.source.glob('2022q[1-4].zip'))
            signature = dict(version=VERSION, manifest_sha256=self.engine.manifest_hash,
                archives=[dict(name=p.name, size=p.stat().st_size, mtime_ns=p.stat().st_mtime_ns)
                          for p in [*paths, *previous_paths]])
            cache = self.cache_dir / 'profiles-v5.json'
            if cache.exists():
                data = json.loads(cache.read_text())
                if data.get('signature') == signature:
                    self.profiles = {int(g): p for g, p in data['profiles'].items()}
                    return
            companies = self.engine.companies
            wanted = {c['adsh'] for c in companies.values()}
            tags = {t for ts in FIELDS.values() for t in ts} | set(EQUITY_TAGS) | {BALANCE_TOTAL}
            facts = defaultdict(lambda: defaultdict(set))
            balance_reports = defaultdict(lambda: defaultdict(list))
            aliases = defaultdict(lambda: defaultdict(dict))
            for path in paths:
                with zipfile.ZipFile(path) as archive:
                    allowed = dict.fromkeys(wanted, tags)
                    if 'pre.txt' in archive.namelist():
                        presentations = defaultdict(lambda: defaultdict(list))
                        for row in archive_rows(archive, 'pre'):
                            adsh, stmt, label = row['adsh'], row['stmt'], row['plabel']
                            if adsh not in wanted:
                                continue
                            if stmt == 'BS' and row['line'].isdecimal():
                                balance_reports[adsh][row['report']].append((int(row['line']), row['tag'], label))
                            if stmt in STATEMENT_ANCHORS:
                                presentations[adsh][stmt, row['report']].append(row)
                        for adsh, reports in presentations.items():
                            aliases[adsh] = statement_aliases(reports)
                            allowed[adsh] = tags | {tag for matches in aliases[adsh].values() for tag in matches}
                    add_numeric_fact(archive_rows(archive, 'num'), facts, allowed)
            equity_tags = {adsh: balance_sheet_equity_tag(reports) for adsh, reports in balance_reports.items()}
            def profile(g, previous=None):
                adsh = companies[g]['adsh']
                return company_financials(self.engine.company(g), facts[adsh], equity_tags.get(adsh), aliases[adsh], previous)

            profiles = {g: profile(g) for g in companies}
            for g, previous in previous_filing_facts(previous_paths, companies, facts, profiles).items():
                profiles[g] = profile(g, previous)
            write_json(cache, dict(signature=signature, profiles=profiles))
            self.profiles = profiles

    def compare(self, snapshot, selected=None, *, include_outliers=False):
        if snapshot['state'] in ('queued', 'retrieving', 'reviewing', 'supplementing'):
            return dict(status='pending', message='Financial comparison appears after peer screening finishes.')
        result = snapshot.get('result')
        if not result:
            return dict(status='unavailable', message='No completed company result is available.')
        self.load()
        companies = [result['target'], *result['peers']]
        for company in companies:
            profile = self.profiles.get(company['gvkey'])
            if profile is None or profile['adsh'] != company['adsh']:
                raise ValueError('Financial filing does not match the saved peer result.')
        peers = [dict(self.profiles[p['gvkey']], match_tier=p.get('match_tier', 'supported'))
                 for p in result['peers']]
        output = compare_financials(self.profiles[result['target']['gvkey']], peers, selected,
                                    include_outliers=include_outliers)
        reserves = sum(p['match_tier'] == 'reserve' and p['gvkey'] in output['selected_peers'] for p in peers)
        if reserves:
            output['scope'] += f' Includes {reserves} reserve candidate(s) with partial business overlap; this benchmark is exploratory.'
        if any(p['match_tier'] == 'unreviewed' and p['gvkey'] in output['selected_peers'] for p in peers):
            output['scope'] += ' This comparison uses unreviewed candidates selected by semantic rank.'
        return dict(output, status='ready', job_id=snapshot['id'], provisional=snapshot['state'] != 'complete')


def main():
    from .engine import PeerEngine
    parser = argparse.ArgumentParser()
    parser.add_argument('--workspace', type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    engine = PeerEngine(args.workspace)
    service = FinancialBenchmarks(engine, args.workspace / 'outputs/peer-chat/financials')
    service.load()
    print(json.dumps(dict(companies=len(service.profiles), available={key: sum(p['values'][key] is not None
        for p in service.profiles.values()) for key, *_ in METRICS}), indent=2))


if __name__ == '__main__':
    main()
