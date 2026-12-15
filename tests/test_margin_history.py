import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from peer_lab.margin_history import five_year_forecasts, margin_history, paired_margin_change


class MarginHistoryTests(unittest.TestCase):
    def test_forecast_uses_five_years_and_excludes_late_comparatives(self):
        history = {year: {'margin': .02 * i, 'filed': f'{year + 1}-03-01'}
                   for i, year in enumerate(range(2019, 2025))}
        history[2024]['margin'] = .30
        forecast = five_year_forecasts(history)[0]
        self.assertEqual(forecast['year'], 2024)
        self.assertAlmostEqual(forecast['prediction'], .10)
        self.assertAlmostEqual(forecast['actual'], .30)
        history[2019]['filed'] = '2025-01-01'
        self.assertNotIn(2024, [item['year'] for item in five_year_forecasts(history)])

    def test_peer_and_sic_coverage_exclude_unavailable_years(self):
        def fact(income):
            return {'period': '2022-12-31', 'filed': '2023-02-20', 'revenue': 100,
                    'operating_income': income, 'source_url': 'https://www.sec.gov/'}

        companies = {1: {'sic3': '382'}, 2: {'sic3': '382'}, 3: {'sic3': '382'}, 4: {'sic3': '356'}}
        panel = {'1': {'2022': fact(24)}, '2': {'2022': fact(0)}, '4': {'2022': fact(12)}}
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / 'annual-margin-sec.json').write_text(json.dumps({'companies': panel}))
            result = margin_history(directory, companies, 1, [2, 3, 4])
        row = result['rows'][0]
        self.assertEqual((row['peer_count'], row['sic_count'], result['sic_total']), (2, 1, 2))
        self.assertEqual((row['peer_median'], row['sic_median']), (.06, 0.))

    def test_fixed_cohorts_use_median_of_each_company_change(self):
        def facts(start, end):
            return {year: {'filed': f'{int(year) + 1}-02-20', 'revenue': 100, 'operating_income': income}
                    for year, income in zip(('2022', '2023'), (start, end)) if income is not None}

        companies = {g: {'sic3': '367' if g != 3 else '357'} for g in range(1, 7)}
        panel = {1: facts(40, -30), 2: facts(10, 40), 3: facts(50, 68),
                 4: facts(60, 25), 5: facts(95, None), 6: facts(None, 100)}
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / 'annual-margin-sec.json').write_text(json.dumps({'companies': panel}))
            result = paired_margin_change(directory, companies, 1, [1, 2, 3, 4, 5, 6, 6], (2022, 2023))
            empty = paired_margin_change(directory, companies, 1, [], (2022, 2023))

        self.assertAlmostEqual(result['target']['change'], -.70)
        self.assertEqual((result['d4']['count'], result['d4']['eligible_count']), (3, 5))
        self.assertEqual([row['gvkey'] for row in result['d4']['rows']], [2, 3, 4])
        self.assertAlmostEqual(result['d4']['change'], .18)
        self.assertAlmostEqual(result['d4']['extra_decline'], .88)
        self.assertEqual((result['sic3']['count'], result['sic3']['eligible_count']), (2, 4))
        self.assertAlmostEqual(result['sic3']['change'], -.025)
        self.assertAlmostEqual(result['sic3']['extra_decline'], .675)
        self.assertIsNone(empty['d4']['change'])
        self.assertIsNone(empty['d4']['extra_decline'])
        self.assertEqual(empty['sic3'], result['sic3'])
