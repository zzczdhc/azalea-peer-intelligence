import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock
import unittest

import numpy as np

from peer_lab.financial_trends import financial_trends
from peer_lab.gross_margin_forecast import gross_margin_forecast, margin_pair
from scripts.evaluate_historical_gross_margin import FilingVectors, error_summary, score_filing
from scripts.prepare_financial_trends import merge_panels
from scripts.prepare_gross_margin_history import latest_visible, missing_filing_quarters


class FinancialTrendsTests(unittest.TestCase):
    def test_additional_financial_archive_preserves_first_public_observation(self):
        first = {'filed':'2025-02-28','accession':'first','value':.35}
        comparative = {'filed':'2026-02-28','accession':'later','value':.36}
        base = {'companies':{'1':{'2024':{'gross_margin':comparative}}},
                'fiscal_years':{},'archives':['2026q1.zip']}
        extra = {'companies':{1:{2024:{'gross_margin':first}}},
                 'fiscal_years':{'first':2024},'archives':['2025q1.zip']}
        merged = merge_panels(base,extra)
        self.assertEqual(merged['companies'],{'1':{'2024':{'gross_margin':first}}})
        self.assertEqual(merged['archives'],['2025q1.zip','2026q1.zip'])

    def test_historical_peer_cohort_selects_only_latest_public_annual_filing(self):
        def filing(issuer, filed, period):
            return dict(gvkey=issuer, filed=filed, period=period, adsh=f'{issuer}-{filed}')

        target = filing(1, '2024-02-01', '2023-12-31')
        current = filing(2, '2024-01-29', '2023-12-31')
        prior = filing(2, '2023-02-04', '2022-12-31')
        future = filing(2, '2024-02-02', '2023-12-31')
        stale = filing(3, '2022-11-01', '2022-08-31')
        self.assertEqual(latest_visible([prior, future, current, stale], target),
                         {1: target, 2: current})

    def test_partial_filing_window_is_flagged_for_coverage_reporting(self):
        present = ['2022q1.zip','2022q2.zip','2022q3.zip','2022q4.zip','2023q1.zip']
        self.assertEqual(missing_filing_quarters('2022-02-28', present),
                         [f'2021q{i}.zip' for i in range(1, 5)])
        self.assertEqual(missing_filing_quarters('2023-02-28', present), [])

    def test_historical_comparison_uses_the_same_rows_for_all_errors(self):
        rows = [
            dict(absolute_errors={'baseline':.10,'semantic':.07,'sic3':.12}),
            dict(absolute_errors={'baseline':.20,'semantic':.04}),
            dict(status='missing_actual'),
        ]
        summary = error_summary(rows)
        self.assertEqual(summary['coverage'],{'baseline':2,'semantic':2,'sic3':1})
        self.assertEqual(summary['matched_count'],1)
        self.assertEqual(summary['mae'],rows[0]['absolute_errors'])

    def test_historical_passage_rank_respects_both_caps(self):
        sections = {
            'business': np.array([[.95], [.90], [.89]]),
            'risk': np.array([[.80], [.70]]),
            'mda': np.array([[.65], [.60]]),
        }
        query = np.array([1.])
        vectors = Mock()
        vectors.vector.side_effect = lambda section, _: sections[section]
        anchors = dict.fromkeys(sections, query)
        self.assertAlmostEqual(score_filing(vectors, 'test', query, anchors),
                               (.95 + .90 + .80 + .70 + .65) / 5)

    def test_reusing_token_windows_keeps_separate_vectors_for_each_accession(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            for section in ('business','risk','mda'):
                index = root/f'data/section_cache/semantic-{section}/index_manifest.json'
                index.parent.mkdir(parents=True)
                index.write_text(json.dumps({'companies':[]}))
            (root/'data/candidate_manifest.json').write_text(json.dumps({'candidates':[]}))
            plan = {'cohorts':[{'status':'pending_vectors','text_accessions':['early','later']}],
                    'filings':{'early':{'gvkey':1},'later':{'gvkey':1}}}
            vectors = FilingVectors(SimpleNamespace(workspace=root,cache=root/'cache'), plan, {})

            def encode(section, accession):
                values = np.array([[.30 if accession == 'early' else .80]],dtype=np.float32)
                path = vectors.cache_path(section,accession)
                path.parent.mkdir(parents=True,exist_ok=True)
                np.save(path,values)
                return values

            vectors.encode_filing = Mock(side_effect=encode)
            self.assertAlmostEqual(float(vectors.vector('business','early')[0,0]),.30)
            self.assertAlmostEqual(float(vectors.vector('business','later')[0,0]),.80)
            self.assertEqual(vectors.encode_filing.call_count,2)

    def test_forecast_filters_later_filings_before_cutoff_and_does_not_backfill_top_100(self):
        def company(g, margin, filed='2023-02-26', period='20221231'):
            return dict(gvkey=g, ticker=f'T{g}', adsh=f'a{g}', filed=filed, period=period,
                        source_url='https://www.sec.gov/', values={'gross_margin': margin}, sic3='381')

        companies = {g: company(g, None) for g in range(1, 105)}
        companies[1] = company(1, .30, filed='2023-02-27')
        companies[2] = company(2, .90, filed='2023-03-01')
        companies[3] = company(3, .40)
        companies[4] = company(4, .60)
        companies[5] = company(5, .90, period='20211231')
        companies[104] = company(104, .90)
        actual = dict(value=.36, period='2023-12-31', filed='2024-02-27',
                      source_url='https://www.sec.gov/')
        def prior(margin):
            return {'2021': {'gross_margin': dict(value=margin, period='2021-12-31',
                                                   filed='2022-02-26')}}

        with TemporaryDirectory() as temporary:
            directory=Path(temporary)
            (directory/'financial-trends.json').write_text(json.dumps(dict(
                fiscal_years={'a1':2022},
                companies={'1': {'2023': {'gross_margin':actual}},
                           '3': prior(.36), '4': prior(.50), '104': prior(.70)})))
            ranked = lambda: ((g, .55) for g in range(2, 105))
            result = gross_margin_forecast(directory, 1, companies, companies, ranked)
            fallback = gross_margin_forecast(directory, 1, companies, companies, lambda: [(3,.55)])

        self.assertEqual(result['year'], 2023)
        self.assertEqual(result['period_ending'], '2023-12')
        self.assertEqual(result['actual'], actual)
        self.assertEqual(result['semantic']['candidate_count'], 100)
        self.assertEqual([row['ticker'] for row in result['semantic']['peers']], ['T3','T4'])
        self.assertAlmostEqual(result['semantic']['peer_median_change'], .07)
        self.assertAlmostEqual(result['semantic']['value'], .3175)
        self.assertAlmostEqual(result['sic3']['value'], .325)
        self.assertTrue(fallback['semantic']['used_baseline'])
        self.assertEqual(fallback['semantic']['value'], .30)

    def test_peer_margin_pair_ignores_future_restatements_and_missing_years(self):
        from datetime import date

        def fact(period, filed, value):
            return dict(period=period, filed=filed, value=value)

        prior = fact('2021-12-31', '2022-02-20', .5)
        current = fact('2022-12-31', '2023-02-26', .45)
        restated = fact('2022-12-31', '2024-02-26', .7)
        stale = fact('2020-12-31', '2021-02-20', .5)
        cutoff, period = date(2023, 2, 27), date(2022, 12, 31)
        self.assertEqual(margin_pair([restated, current, prior], cutoff, period), (current, prior))
        self.assertIsNone(margin_pair([restated, prior], cutoff, period))
        self.assertIsNone(margin_pair([current, stale], cutoff, period))

    def test_forecast_selects_next_fiscal_period_and_first_public_actual(self):
        company=dict(gvkey=1, ticker='Target', adsh='base', filed='2023-02-24',
                     period='20230131', values={'gross_margin':.57}, sic3='367')
        first=dict(value=.7272, period='2024-01-31', filed='2024-02-21')
        later=dict(value=.73, period='2024-01-31', filed='2026-02-25')
        skipped=dict(value=.75, period='2025-01-31', filed='2025-02-26')
        with TemporaryDirectory() as temporary:
            directory=Path(temporary)
            (directory/'financial-trends.json').write_text(json.dumps(dict(
                fiscal_years={'base':2022},
                companies={'1':{'2024':{'gross_margin':later},
                                '2025':{'gross_margin':skipped},
                                '2023':{'gross_margin':first}}})))
            result=gross_margin_forecast(directory,1,{1:company},{1:company},lambda: [])

        self.assertEqual(result['period_ending'],'2024-01')
        self.assertEqual(result['actual'],first)

    def test_five_years_show_only_target_and_two_group_medians(self):
        def company(g):
            return {'gvkey': g, 'ticker': f'T{g}', 'adsh': f'a{g}', 'period': '20240131'}

        def point(value):
            return {'cash_flow_margin': {'value': value, 'source_url': 'https://www.sec.gov/'}}

        financials = {'target': company(1), 'peers': [company(g) for g in range(2, 7)],
                      'selected_peers': [2, 3, 4, 5]}
        companies = {'1': {'2021': point(-.2), '2023': point(-.1)}}
        for gvkey, value in enumerate([.10, .20, .30, -120, 500], 2):
            companies[str(gvkey)] = {'2023': point(value)}
        companies['7'] = {'2023': point(.50)}
        dataset = {'fiscal_years': {'a1': 2023}, 'companies': companies}
        industries = {g: {'sic3': '369' if g in (1, 3, 4, 7) else '362'} for g in range(1, 8)}
        with TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / 'financial-trends.json').write_text(json.dumps(dataset))
            (directory / 'financial-trends-supplement.json').write_text(json.dumps({
                'companies': {'1': {'2019': point(.05), '2021': point(.09)}}}))
            result = financial_trends(directory, financials, industries)
            with_extremes = financial_trends(directory, {**financials, 'include_outliers': True}, industries)

        self.assertEqual(result['years'], [2019, 2020, 2021, 2022, 2023])
        self.assertEqual([metric['key'] for metric in result['metrics']], ['cash_flow_margin'])
        series = result['metrics'][0]['series']
        self.assertEqual([line['key'] for line in series], ['target', 'peers', 'sic3'])
        self.assertEqual([point['value'] if point else None for point in series[0]['points']],
                         [.05, None, -.2, None, -.1])
        peer = series[1]['points'][-1]
        self.assertEqual(peer, dict(value=.20, count=3, available_count=4, outlier_count=1))
        sic = series[2]['points'][-1]
        self.assertEqual(sic, dict(value=.30, count=3, available_count=3, outlier_count=0))
        self.assertAlmostEqual(with_extremes['metrics'][0]['series'][1]['points'][-1]['value'], .15)
