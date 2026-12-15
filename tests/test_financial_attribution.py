import copy
import json
from pathlib import Path
import tempfile
import unittest

from peer_lab.financial_attribution import FinancialAttribution, select_passages, validate_assessment


EVIDENCE = [
    dict(id='B0', section='business', text='We develop endpoint detection and response software.'),
    dict(id='M0', section='mda', text='Revenue increased 50% due to sales of additional endpoints to existing customers. Operating cash flow was $10 million.'),
]
QUESTION = 'Which companies develop and sell software that detects threats on enterprise endpoints, comparable to Example?'


def output(text='Sales of additional endpoints to existing customers drove revenue growth.', relation='direct', ids=None):
    topic = dict(allocation='separate_business_figures', drivers=[dict(text=text,relation=relation,evidence_ids=ids or ['M0'])],
                 limitation='No endpoint-only financial measure is disclosed.')
    return dict(business_scope=dict(match='direct',explanation='The issuer supplies endpoint security software.',evidence_ids=['B0']),
                topics={k:copy.deepcopy(topic) for k in ('growth','profitability','cash_flow')})


class FakeIndex:
    hash='index-hash'
    rows={1:{'source_sha256':'sha'},2:{'source_sha256':'sha'},3:{'source_sha256':'sha'}}
    def document(self,g):
        text='We sell endpoint security software. Revenue increased 50% as customers added endpoints. Net cash provided by operating activities was $10 million.'
        return [dict(text=text,start=0,end=len(text))],text


class FakeEngine:
    manifest_hash='manifest'
    indices={'semantic':{'business':FakeIndex(),'mda':FakeIndex()}}
    def __init__(self,fail=False):self.calls=0;self.fail=fail
    def company(self,g):return dict(gvkey=g,name=f'Company {g}',ticker=f'C{g}',adsh=str(g))
    def call_llm(self,*args):
        self.calls+=1
        if self.fail:raise RuntimeError('offline')
        value=output(ids=['M0'])
        return value,dict(raw_output=json.dumps(value),usage={})


def snapshot():
    return dict(id='example',state='complete',request={'question':QUESTION},result={
        'question_en':QUESTION,'criteria':[], 'target':dict(gvkey=1,adsh='1',name='Company 1'),
        'peers':[dict(gvkey=g,adsh=str(g),name=f'Company {g}') for g in (2,3)]})


class QuestionDriverTests(unittest.TestCase):
    def test_narrative_never_promotes_consolidated_totals_to_segment_figures(self):
        result=validate_assessment(output(),EVIDENCE,QUESTION)
        self.assertEqual(result['topics']['growth']['allocation'],'qualitative_link_only')
        self.assertEqual(result['topics']['growth']['drivers'][0]['relation'],'direct')

    def test_generic_cash_flow_or_subscription_growth_is_context_for_endpoint_question(self):
        result=validate_assessment(output('Operating cash flow was $10 million.'),EVIDENCE,QUESTION)
        self.assertEqual(result['topics']['cash_flow']['drivers'][0]['relation'],'context')
        self.assertEqual(result['topics']['cash_flow']['allocation'],'company_figures_only')

    def test_invalid_or_business_only_citations_cannot_support_financial_drivers(self):
        for ids in (['foreign-company-id'],['B0']):
            result=validate_assessment(output(ids=ids),EVIDENCE,QUESTION)
            self.assertEqual(result['topics']['growth']['drivers'],[])

    def test_unsupported_numeric_claim_is_removed(self):
        result=validate_assessment(output('Endpoint revenue increased 999%.'),EVIDENCE,QUESTION)
        self.assertEqual(result['topics']['growth']['drivers'],[])
        self.assertTrue(result['validation_warnings'])

    def test_filing_page_number_cannot_be_reinterpreted_as_a_customer_count(self):
        evidence=copy.deepcopy(EVIDENCE)
        evidence[1]['text']='67 Customers with ARR grew 74% to 905. Customers added endpoints.'
        result=validate_assessment(output('67 customers grew 74% to 905 through endpoint expansion.'),evidence,QUESTION)
        self.assertEqual(result['topics']['growth']['drivers'],[])

    def test_unconfirmed_business_cannot_get_question_specific_financial_attribution(self):
        value=output();value['business_scope']['match']='unconfirmed'
        result=validate_assessment(value,EVIDENCE,QUESTION)
        self.assertEqual(result['topics']['growth']['drivers'][0]['relation'],'context')

    def test_explicit_denial_of_the_requested_role_overrides_a_partial_match(self):
        value=output();value['business_scope'].update(match='partial',explanation='The issuer does not explicitly develop endpoint software.')
        result=validate_assessment(value,EVIDENCE,QUESTION)
        self.assertEqual(result['business_scope']['match'],'unconfirmed')
        self.assertEqual(result['topics']['growth']['drivers'][0]['relation'],'context')

    def test_incomplete_business_explanation_is_not_shown_as_a_truncated_claim(self):
        value=output();value['business_scope']['explanation']='The issuer offers related products ' * 9
        result=validate_assessment(value,EVIDENCE,QUESTION)
        self.assertTrue(result['business_scope']['explanation'].endswith('.'))

    def test_reported_acquisition_contribution_is_context_with_an_exact_source_span(self):
        text='Revenue increased by $28.6 million from the Attivo acquisition.'
        evidence=copy.deepcopy(EVIDENCE)
        evidence[1].update(text=text,start=100,end=100+len(text),source_url='/api/source?gvkey=1&section=mda&start=100&end=200')
        value=output();value['topics']['growth']['drivers']=[]
        result=validate_assessment(value,evidence,QUESTION)
        driver=result['topics']['growth']['drivers'][0];quote=driver['citations'][0]
        self.assertEqual(driver['relation'],'context')
        self.assertEqual(text[quote['start']-100:quote['end']-100],quote['text'])
        self.assertNotIn('28.6',driver['text'])

    def test_acquisition_forecast_is_not_a_realized_growth_driver(self):
        evidence=copy.deepcopy(EVIDENCE)
        evidence[1].update(text='We expect revenue to increase $20 million from the acquisition.',start=0,end=70,source_url='/api/source?gvkey=1&section=mda&start=0&end=70')
        value=output();value['topics']['growth']['drivers']=[]
        result=validate_assessment(value,evidence,QUESTION)
        self.assertEqual(result['topics']['growth']['drivers'],[])

    def test_original_source_spans_and_quoted_screening_passages_are_checked(self):
        engine=FakeEngine();chunks,text=engine.indices['semantic']['business'].document(1)
        ref=dict(start=0,end=34,text=text[:34],source_sha256='sha',source_url='/api/source?gvkey=1&section=business')
        evidence=select_passages(engine,1,QUESTION,[ref])
        for e in evidence:self.assertEqual(text[e['start']:e['end']],e['text'])
        self.assertTrue(any(e['id']=='R0' for e in evidence))
        ref['source_sha256']='wrong'
        self.assertFalse(any(e['id']=='R0' for e in select_passages(engine,1,QUESTION,[ref])))

    def test_status_is_read_only_and_completed_analysis_is_reused(self):
        engine=FakeEngine();snap=snapshot();original=copy.deepcopy(snap)
        with tempfile.TemporaryDirectory() as folder:
            service=FinancialAttribution(engine,folder)
            self.assertEqual(service.status(snap)['state'],'not_started');self.assertEqual(engine.calls,0)
            service.start(snap);service.executor.shutdown(wait=True)
            self.assertEqual(service.status(snap)['state'],'complete');self.assertEqual(engine.calls,3)
            self.assertEqual(service.start(snap)['state'],'complete');self.assertEqual(engine.calls,3)
            self.assertEqual(snap,original)
            changed=copy.deepcopy(snap);changed['request']['question']='A different business question'
            self.assertEqual(service.status(changed)['state'],'not_started')

    def test_two_model_failures_stop_the_bounded_analysis_without_fabricated_drivers(self):
        engine=FakeEngine(fail=True)
        with tempfile.TemporaryDirectory() as folder:
            service=FinancialAttribution(engine,folder);service.start(snapshot());service.executor.shutdown(wait=True)
            result=service.status(snapshot())
            self.assertEqual(result['state'],'failed');self.assertEqual(engine.calls,2)
            self.assertTrue(all(c['status']=='error' for c in result['companies']))

    def test_interrupted_process_can_be_resumed_and_active_screening_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            service=FinancialAttribution(FakeEngine(),folder)
            key,_,_=service.identity(snapshot())
            Path(folder,key+'.json').write_text(json.dumps(dict(state='running')))
            self.assertEqual(service.status(snapshot())['state'],'failed')
            with self.assertRaises(ValueError):service.status(dict(snapshot(),state='reviewing'))
            service.executor.shutdown(wait=True)


if __name__=='__main__':unittest.main()
