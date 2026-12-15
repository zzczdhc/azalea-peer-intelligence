import copy
import unittest

from peer_lab.growth_adjustment import add_growth_adjustments,growth_adjustment


QUESTION='Which companies sell endpoint threat detection software, comparable to Example?'
QUOTE='In 2023, endpoint software accounted for 60% of the total revenue increase.'


def company(g=1,growth=.2):
    return dict(gvkey=g,adsh=str(g),period='20231231',values={'revenue_growth':growth})


def assessment(quote=QUOTE,relation='direct'):
    source=dict(section='mda',start=100,end=100+len(quote),text=quote,
        source_url=f'/api/source?gvkey=1&section=mda&start=100&end={100+len(quote)}')
    return dict(company=company(),status='ready',assessment=dict(business_scope={'match':'direct'},
        topics={'growth':{'drivers':[dict(text=quote,relation=relation,citations=[source])]}}))


class GrowthAdjustmentTests(unittest.TestCase):
    def test_disclosed_sixty_percent_share_makes_twenty_percent_growth_twelve_percent(self):
        result=growth_adjustment(company(),assessment(),QUESTION)
        self.assertEqual(result['status'],'available')
        self.assertEqual(result['share_percent'],60)
        self.assertAlmostEqual(result['adjusted_growth'],.12)
        self.assertAlmostEqual(result['change_pp'],-8)
        self.assertEqual(result['citations'][0]['text'],QUOTE)

    def test_a_revenue_mix_percentage_or_growth_rate_is_not_a_growth_contribution_share(self):
        for quote in ('Endpoint software represented 60% of total revenue in 2023.',
                      'Endpoint software revenue grew 60% in 2023.',
                      'Revenue increased 20% in 2023 and endpoint software represented 60% of revenue.'):
            self.assertIsNone(growth_adjustment(company(),assessment(quote),QUESTION)['adjusted_growth'])

    def test_qualitative_direct_match_alone_never_becomes_a_weight(self):
        self.assertIsNone(growth_adjustment(company(),assessment('Growth was driven by more endpoint deployments.'),QUESTION)['share_percent'])
        self.assertIsNone(growth_adjustment(company(),assessment(relation='partial'),QUESTION)['share_percent'])

    def test_source_must_contain_the_claimed_allocation_percentage(self):
        row=assessment();row['assessment']['topics']['growth']['drivers'][0]['text']=QUOTE.replace('60%','90%')
        self.assertIsNone(growth_adjustment(company(),row,QUESTION)['adjusted_growth'])

    def test_future_wrong_year_unrelated_business_and_wrong_filing_are_not_usable(self):
        for quote in (QUOTE.replace('accounted','will account'),QUOTE.replace('2023','2022'),
                      QUOTE.replace('endpoint software','online retail')):
            self.assertIsNone(growth_adjustment(company(),assessment(quote),QUESTION)['adjusted_growth'])
        row=assessment();row['company']['adsh']='different'
        self.assertIsNone(growth_adjustment(company(),row,QUESTION)['adjusted_growth'])

    def test_missing_share_and_real_zero_share_are_distinct(self):
        self.assertIsNone(growth_adjustment(company(),None,QUESTION)['adjusted_growth'])
        result=growth_adjustment(company(),assessment(QUOTE.replace('60%','0%')),QUESTION)
        self.assertEqual(result['adjusted_growth'],0)
        self.assertAlmostEqual(result['change_pp'],-20)

    def test_negative_growth_and_contributions_over_one_hundred_percent_are_preserved(self):
        self.assertAlmostEqual(growth_adjustment(company(growth=-.2),assessment(),QUESTION)['adjusted_growth'],-.12)
        self.assertAlmostEqual(growth_adjustment(company(),assessment(QUOTE.replace('60%','120%')),QUESTION)['adjusted_growth'],.24)

    def test_conflicting_shares_stay_not_applicable(self):
        row=assessment();driver=copy.deepcopy(assessment(QUOTE.replace('60%','40%'))['assessment']['topics']['growth']['drivers'][0])
        row['assessment']['topics']['growth']['drivers'].append(driver)
        self.assertIsNone(growth_adjustment(company(),row,QUESTION)['adjusted_growth'])

    def test_enrichment_does_not_mutate_company_cache_and_medians_use_only_available_selected_peers(self):
        finance=dict(status='ready',target=company(),peers=[company(2),company(3)],selected_peers=[2,3],metrics=[])
        row=assessment();peer=assessment();peer['company']=company(2)
        analysis={'state':'complete','key':'key','completed':2,'companies':[row,peer]};original=copy.deepcopy(finance)
        result=add_growth_adjustments(finance,analysis,QUESTION)
        self.assertEqual(finance,original)
        metric=result['metrics'][0]
        self.assertEqual(metric['peer_count'],1);self.assertAlmostEqual(metric['peer_median'],.12)
        different=add_growth_adjustments(finance,analysis,'Which companies operate airlines?')
        self.assertIsNone(different['target']['values']['adjusted_growth'])


if __name__=='__main__':unittest.main()
