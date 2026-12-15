from collections import defaultdict
import copy
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import zipfile

from peer_lab.financials import (balance_sheet_equity_tag, company_financials, compare_financials,
                                 FinancialBenchmarks, previous_filing_facts, statement_aliases)
from peer_lab.risk_predictions import model_inputs, prediction_view


def profile(g=1, updates=None, equity_tag=None, aliases=None):
    facts = defaultdict(set)
    for tag, end, qtrs, value in [
        ('Revenues', '20221231', 4, 200), ('Revenues', '20211231', 4, 100),
        ('NetIncomeLoss', '20221231', 4, -10), ('OperatingIncomeLoss', '20221231', 4, -20),
        ('GrossProfit', '20221231', 4, 120), ('Assets', '20221231', 0, 400),
        ('Assets', '20211231', 0, 200), ('Liabilities', '20221231', 0, 100),
        ('AssetsCurrent', '20221231', 0, 80), ('LiabilitiesCurrent', '20221231', 0, 40),
        ('NetCashProvidedByUsedInOperatingActivities', '20221231', 4, 0),
    ]:
        facts[tag, end, qtrs].add(value)
    for key, value in (updates or {}).items():
        facts[key] = set(value)
    company = dict(gvkey=g, adsh=str(g), period='20221231', name=f'Company {g}', filed='2023-02-01')
    return company_financials(company, facts, equity_tag, aliases)


class FinancialComparisonTests(unittest.TestCase):
    def test_credit_benchmark_uses_filing_values_and_separates_growth(self):
        target = profile(updates={
            ('CashAndCashEquivalentsAtCarryingValue', '20221231', 0): {10},
            ('PropertyPlantAndEquipmentNet', '20221231', 0): {80},
            ('DepreciationDepletionAndAmortization', '20221231', 4): {30},
            ('InterestExpense', '20221231', 4): {5},
        })
        comparison = compare_financials(target, [profile(2)])
        self.assertEqual(len(comparison['credit_groups']), 7)
        values = target['values']
        self.assertEqual(values['ebitda_to_interest_expense'], 2)
        self.assertEqual(values['cash_ratio'], .25)
        self.assertEqual(values['tangible_fixed_assets_to_assets'], .2)
        self.assertEqual(values['working_capital_to_assets'], .1)
        self.assertEqual(values['profit_to_assets'], -.025)
        self.assertEqual(values['roa'], -10 / 300)
        self.assertEqual(values['log_assets'], math.log(400))
        model = model_inputs(comparison)
        self.assertEqual(len(model['feature_definitions']), 12)
        self.assertNotIn('revenue_growth', model['inputs'][0]['features'])
        self.assertIsNone(model['inputs'][1]['features']['cash_ratio'])

    def test_predictions_are_matched_to_filing_date_and_selected_peers(self):
        comparison = compare_financials(profile(), [profile(2), profile(3)], [2])
        self.assertEqual(prediction_view(comparison, None)['status'], 'unconfigured')
        model = model_inputs(comparison)
        self.assertEqual([row['accession'] for row in model['inputs']], ['1', '2'])
        payload = dict(schema_version=1, feature_basis=model['feature_basis'],
                       model=dict(name='Example', version='1', event='Default', population='Test',
                                  horizon_months=12, trained_through='2022-12-31'),
                       predictions=[dict(accession='1', as_of='2023-02-02', probability=.1),
                                    dict(accession='2', as_of='2023-02-01', probability=0),
                                    dict(accession='3', as_of='2023-02-01', probability=.9)])
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'predictions.json'
            path.write_text(json.dumps(payload))
            result = prediction_view(comparison, path)
            self.assertEqual(result['status'], 'ready')
            self.assertEqual(result['predictions'], [dict(ticker='Company 2', as_of='2023-02-01', probability=0)])
            payload['model']['trained_through'] = '2023-02-03'
            path.write_text(json.dumps(payload))
            self.assertEqual(prediction_view(comparison, path)['status'], 'invalid')

    def test_annual_ratios_use_average_assets_and_preserve_zero_and_losses(self):
        p = profile()
        self.assertEqual(p['values']['revenue_growth'], 1)
        self.assertEqual(p['values']['gross_margin'], .6)
        self.assertEqual(p['values']['operating_margin'], -.1)
        self.assertEqual(p['values']['cash_flow_margin'], 0)
        self.assertEqual(p['values']['roa'], -10 / 300)
        self.assertEqual(p['values']['asset_turnover'], 200 / 300)
        self.assertEqual(p['values']['current_ratio'], 2)

    def test_missing_expense_does_not_drop_other_metrics_or_invent_zero(self):
        p = profile()
        self.assertIsNone(p['values']['rd_ratio'])
        self.assertEqual(p['values']['gross_margin'], .6)

    def test_conflicting_gross_profit_is_not_masked_by_a_fallback(self):
        p = profile(updates={('GrossProfit', '20221231', 4): {120, 130},
                             ('CostOfRevenue', '20221231', 4): {80}})
        self.assertIsNone(p['values']['gross_margin'])

    def test_missing_gross_profit_can_be_derived_from_complete_cost(self):
        p = profile(updates={('GrossProfit', '20221231', 4): set(),
                             ('CostOfRevenue', '20221231', 4): {80}})
        self.assertEqual(p['values']['gross_margin'], .6)
        self.assertIn('CostOfRevenue', p['fields']['gross_profit']['tag'])

    def test_missing_liabilities_use_the_verified_balance_sheet_equity_subtotal(self):
        rows = [(1, 'Assets', 'Total Assets'), (3, 'LiabilitiesCurrent', 'Total current liabilities'),
                (7, 'StockholdersEquity', 'Total equity'), (8, 'LiabilitiesAndStockholdersEquity', 'Total')]
        equity_tag = balance_sheet_equity_tag({'balance-sheet': rows})
        p = profile(updates={('Liabilities', '20221231', 0): set(),
                             ('StockholdersEquity', '20221231', 0): {250},
                             ('LiabilitiesAndStockholdersEquity', '20221231', 0): {400}}, equity_tag=equity_tag)
        self.assertEqual(p['values']['liabilities_ratio'], .375)
        self.assertEqual(p['availability']['liabilities_ratio']['derivations'], ['Assets − StockholdersEquity'])

    def test_balance_sheet_equity_check_rejects_incomplete_or_temporary_equity(self):
        rows = [(1, 'Assets', 'Total Assets'), (7, 'StockholdersEquity', 'Total equity'),
                (8, 'LiabilitiesAndStockholdersEquity', 'Total')]
        for tag, label in (('NoncontrollingInterest', 'Non-controlling interests'),
                           ('CompanyPreferred', 'Redeemable preferred stock')):
            with self.subTest(tag=tag):
                self.assertIsNone(balance_sheet_equity_tag({'balance-sheet': rows + [(6, tag, label)]}))

    def test_balance_sheet_fallback_preserves_conflicts_and_requires_matching_totals(self):
        shared = {('StockholdersEquity', '20221231', 0): {250}}
        for total, liabilities in ((399, set()), (400, {100, 120})):
            p = profile(updates={**shared, ('Liabilities', '20221231', 0): liabilities,
                                 ('LiabilitiesAndStockholdersEquity', '20221231', 0): {total}},
                        equity_tag='StockholdersEquity')
            self.assertIsNone(p['values']['liabilities_ratio'])

    def test_current_ratio_can_use_reported_totals_less_noncurrent_amounts(self):
        p = profile(updates={('AssetsCurrent', '20221231', 0): set(),
                             ('AssetsNoncurrent', '20221231', 0): {320},
                             ('LiabilitiesCurrent', '20221231', 0): set(),
                             ('LiabilitiesNoncurrent', '20221231', 0): {60}})
        self.assertEqual(p['values']['current_ratio'], 2)
        self.assertEqual(p['availability']['current_ratio']['derivations'],
                         ['Assets − AssetsNoncurrent', 'Liabilities − LiabilitiesNoncurrent'])

    def test_exact_primary_statement_alias_uses_the_reported_amount(self):
        p = profile(updates={('Issuer:DirectCost', '20221231', 4): {80},
                             ('GrossProfit', '20221231', 4): set()},
                    aliases={'cost_of_revenue': {'Issuer:DirectCost': 'Cost of sales'}})
        self.assertEqual(p['values']['gross_margin'], .6)
        self.assertEqual(p['fields']['cost_of_revenue']['matched_statement_label'], 'Cost of sales')

    def test_primary_labels_cannot_change_the_scope_of_standard_tags(self):
        rows = [dict(tag=tag, plabel=label, version='us-gaap/2022', inpth='0', negating='0') for tag, label in (
            ('Assets', 'Total assets'), ('LiabilitiesAndStockholdersEquity', 'Total liabilities and equity'),
            ('LiabilitiesNoncurrent', 'Total liabilities'),
            ('LiabilitiesOtherThanLongtermDebtNoncurrent', 'Total noncurrent liabilities'))]
        aliases = statement_aliases({('BS', '4'): rows})
        self.assertNotIn('liabilities', aliases)
        self.assertNotIn('noncurrent_liabilities', aliases)

    def test_missing_revenue_uses_the_same_gross_profit_and_cost_at_both_dates(self):
        p = profile(updates={('Revenues', '20221231', 4): set(),
                             ('GrossProfit', '20211231', 4): {70},
                             ('CostOfRevenue', '20221231', 4): {80},
                             ('CostOfRevenue', '20211231', 4): {30}})
        self.assertEqual(p['values']['revenue_growth'], 1)
        self.assertEqual(p['fields']['revenue']['tag'], 'GrossProfit + CostOfRevenue')
        self.assertEqual(p['fields']['prior_revenue']['period'], '20211231')

    def test_prior_filing_lookup_uses_same_tag_and_excludes_late_filings(self):
        current = profile(updates={('Revenues', '20211231', 4): set()})
        company = {'cik': 10, 'adsh': 'current', 'period': 20221231, 'filed': '2023-02-01'}
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'history.zip'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('sub.txt', 'adsh\tcik\tform\tperiod\tfiled\n'
                    'previous\t10\t10-K\t20211231\t20220201\n'
                    'late\t10\t10-K\t20211231\t20230301\n')
                archive.writestr('num.txt', 'adsh\ttag\tversion\tddate\tqtrs\tuom\tvalue\tcoreg\n'
                    'previous\tRevenues\tus-gaap/2022\t20211231\t4\tUSD\t100\t\n'
                    'late\tRevenues\tus-gaap/2022\t20211231\t4\tUSD\t150\t\n')
            previous = previous_filing_facts([path], {1: company}, {'current': {}}, {1: current})[1]['revenue']
        self.assertEqual(previous['value'], 100)
        self.assertEqual(previous['source_accession'], 'previous')

    def test_missing_prior_assets_never_substitutes_ending_assets(self):
        p = profile(updates={('Assets', '20211231', 0): set()})
        self.assertIsNone(p['values']['roa'])
        self.assertIsNone(p['values']['asset_turnover'])
        self.assertEqual(p['values']['liabilities_ratio'], .25)

    def test_nonpositive_denominators_are_unavailable(self):
        p = profile(updates={('LiabilitiesCurrent', '20221231', 0): {0},
                             ('Revenues', '20211231', 4): {-100}})
        self.assertIsNone(p['values']['current_ratio'])
        self.assertIsNone(p['values']['revenue_growth'])

    def test_prior_revenue_uses_same_tag_and_annual_comparable_period(self):
        p = profile(updates={('Revenues', '20211231', 4): set(),
                             ('SalesRevenueNet', '20211231', 4): {100},
                             ('Revenues', '20220930', 4): {100}})
        self.assertIsNone(p['values']['revenue_growth'])

    def test_interest_income_growth_is_separate_from_revenue(self):
        p = profile(updates={
            ('Revenues', '20221231', 4): set(),
            ('InterestIncomeDebtSecuritiesOperating', '20221231', 4): {228432},
            ('InterestIncomeDebtSecuritiesOperating', '20211231', 4): {80478},
            ('InterestIncomeExpenseNet', '20221231', 4): {107638},
            ('InterestIncomeExpenseNet', '20211231', 4): {73368},
        })
        self.assertIsNone(p['fields']['revenue'])
        self.assertIsNone(p['values']['revenue_growth'])
        self.assertIsNone(p['values']['cash_flow_margin'])
        self.assertAlmostEqual(p['values']['interest_income_growth'], 228432 / 80478 - 1)
        self.assertAlmostEqual(p['values']['net_interest_income_growth'], 107638 / 73368 - 1)
        self.assertIn('not substituted', p['availability']['cash_flow_margin']['reason'])
        result = compare_financials(p, [profile(2)])
        self.assertEqual(result['preferred_group'], 'financial_income')
        self.assertEqual({m['key'] for m in result['metrics'] if m['group'] == 'financial_income'},
                         {'interest_income_growth', 'net_interest_income_growth'})

    def test_interest_growth_requires_prior_same_tag_and_positive_base(self):
        p = profile(updates={
            ('InterestIncomeOperating', '20221231', 4): {100},
            ('InterestIncomeDebtSecuritiesOperating', '20211231', 4): {80},
            ('InterestIncomeExpenseNet', '20221231', 4): {20},
            ('InterestIncomeExpenseNet', '20211231', 4): {-10},
        })
        self.assertIsNone(p['values']['interest_income_growth'])
        self.assertIn('prior interest income', p['availability']['interest_income_growth']['reason'])
        self.assertIsNone(p['values']['net_interest_income_growth'])
        self.assertEqual(p['availability']['net_interest_income_growth']['status'], 'invalid_denominator')

    def test_zero_current_interest_income_is_a_real_decline_not_missing(self):
        p = profile(updates={('InterestIncomeOperating', '20221231', 4): {0},
                             ('InterestIncomeOperating', '20211231', 4): {100}})
        self.assertEqual(p['values']['interest_income_growth'], -1)
        self.assertEqual(p['availability']['interest_income_growth']['status'], 'available')

    def test_missing_and_conflicting_ratio_inputs_have_explanations(self):
        p = profile(updates={('AssetsCurrent', '20221231', 0): set(),
                             ('LiabilitiesCurrent', '20221231', 0): set(),
                             ('GrossProfit', '20221231', 4): {120, 130}})
        self.assertEqual(p['availability']['current_ratio']['missing_fields'],
                         ['current_assets', 'current_liabilities'])
        self.assertEqual(p['availability']['gross_margin']['status'], 'conflicting_input')
        self.assertIn('gross profit', p['availability']['gross_margin']['reason'])
        rows={r['key']:r for r in compare_financials(p, []).get('metrics')}
        self.assertIn('current assets', rows['current_ratio']['target_reason'])
        self.assertFalse(any(r['group']=='financial_income' for r in rows.values()))

    def test_median_excludes_target_deduplicates_peers_and_counts_per_metric(self):
        target = profile(1)
        peer1, peer2 = profile(2), profile(3)
        peer1['values']['gross_margin'] = .2
        peer2['values']['gross_margin'] = .4
        peer1['values']['rd_ratio'] = .3
        result = compare_financials(target, [target, peer1, peer1, peer2])
        rows = {r['key']: r for r in result['metrics']}
        self.assertAlmostEqual(rows['gross_margin']['peer_median'], .3)
        self.assertAlmostEqual(rows['gross_margin']['gap'], .3)
        self.assertEqual(rows['gross_margin']['peer_count'], 2)
        self.assertEqual(rows['rd_ratio']['peer_count'], 1)
        self.assertIsNone(rows['rd_ratio']['gap'])

    def test_manual_selection_changes_only_benchmark_and_supports_empty_selection(self):
        target, peer = profile(1), profile(2)
        original = copy.deepcopy([target, peer])
        result = compare_financials(target, [peer], selected=[])
        self.assertTrue(all(r['peer_median'] is None and r['peer_count'] == 0 for r in result['metrics']))
        self.assertEqual([target, peer], original)
        with self.assertRaises(ValueError):
            compare_financials(target, [peer], selected=[999])

    def test_extreme_values_are_excluded_per_metric_and_can_be_restored(self):
        target = profile(1)
        target['values']['operating_margin'] = -200
        peers = [profile(g) for g in range(2, 9)]
        for p, value in zip(peers, [-118, -12.34, -.43, -.36, .17, .18, .21]):
            p['values']['operating_margin'] = value

        default = compare_financials(target, peers)
        rows = {row['key']: row for row in default['metrics']}
        margin = rows['operating_margin']
        self.assertEqual(margin['outlier_peer_ids'], [2, 3])
        self.assertEqual((margin['peer_count'], margin['peer_median'], margin['raw_peer_median']), (5, .17, -.36))
        self.assertEqual(margin['target'], -200)
        self.assertEqual(rows['revenue_growth']['peer_count'], 7)
        self.assertEqual(default['peers'][0]['values']['operating_margin'], -118)

        restored = compare_financials(target, peers, include_outliers=True)
        margin = next(row for row in restored['metrics'] if row['key'] == 'operating_margin')
        self.assertEqual((margin['peer_count'], margin['peer_median']), (7, -.36))
        self.assertEqual(margin['outlier_peer_ids'], [2, 3])

        limited = compare_financials(target, peers, selected=[2, 6, 7])
        margin = next(row for row in limited['metrics'] if row['key'] == 'operating_margin')
        self.assertEqual((margin['peer_count'], margin['outlier_peer_ids']), (3, []))

    def test_service_never_reads_archives_for_an_active_query(self):
        service = object.__new__(FinancialBenchmarks)
        self.assertEqual(service.compare({'state': 'reviewing'})['status'], 'pending')

    def test_service_rejects_a_different_filing_and_preserves_snapshot(self):
        service = object.__new__(FinancialBenchmarks)
        service.profiles = {1: profile(1), 2: profile(2)}
        service.load = lambda: None
        snapshot = {'id': 'example', 'state': 'complete', 'result': {
            'target': {'gvkey': 1, 'adsh': '1'}, 'peers': [{'gvkey': 2, 'adsh': '2'}]}}
        original = copy.deepcopy(snapshot)
        result = service.compare(snapshot)
        self.assertEqual(result['selected_peers'], [2])
        self.assertEqual(snapshot, original)
        snapshot['result']['peers'][0]['adsh'] = 'different'
        with self.assertRaisesRegex(ValueError, 'filing'):
            service.compare(snapshot)

    def test_reserve_status_is_visible_and_follows_financial_selection(self):
        service = object.__new__(FinancialBenchmarks)
        service.profiles = {1: profile(1), 2: profile(2)}
        service.load = lambda: None
        snapshot = {'id': 'example', 'state': 'complete', 'result': {
            'target': {'gvkey': 1, 'adsh': '1'},
            'peers': [{'gvkey': 2, 'adsh': '2', 'match_tier': 'reserve'}]}}
        original = copy.deepcopy(snapshot)
        result = service.compare(snapshot)
        self.assertEqual(result['peers'][0]['match_tier'], 'reserve')
        self.assertIn('Includes 1 reserve', result['scope'])
        self.assertNotIn('Includes', service.compare(snapshot, selected=[])['scope'])
        self.assertEqual(snapshot, original)


if __name__ == '__main__':
    unittest.main()
