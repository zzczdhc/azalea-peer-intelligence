import copy
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock,patch
from types import SimpleNamespace

from peer_lab.chat_engine import ChatEngine,POLICY,cited_sentences
from peer_lab.criterion_review import business_question, prepare_criteria, review_criteria
from peer_lab.chat_server import ChatJobs, D4_QUESTION
from peer_lab.full_semantic import FullUniverseChatEngine


def company(g,round_number=1):
    return {'gvkey':g,'name':f'Company {g}','adsh':str(g),'filed':'2023-01-01',
        'rrf_rank':g-1,'rrf_score':1/g,'channels':{},'evidence':[],'review':None,'round':round_number}


class FakeEngine:
    companies={1:{}}
    screen_code_sha256='fixture'

    def __init__(self, counts=None, fail=False):
        self.counts=counts or {}
        self.fail=fail
        self.calls=[]
        self.specifications=[]

    def llm_health(self):
        return {'available': True}

    def prepare_chat_question(self, target, question, criteria):
        business, reporting=business_question(question)
        return {'scope':'company','scope_detail':'','retrieval_query':business,
                'criteria':['Products','Customers','Revenue model'],
                'reporting_preferences':[reporting] if reporting else []}, None

    def prepare_d4_question(self, target, question):
        fields = {'Products and services': 'Water meters', 'Customers': 'Utilities', 'Revenue model': 'Product sales'}
        return {'scope': 'company', 'scope_detail': '', 'criterion_mode': 'profile_overlap',
                'retrieval_query': 'Water meters Utilities Product sales', 'd4_fields': fields,
                'criteria': [k + ' — ' + v for k, v in fields.items()], 'reporting_preferences': []}, {'model': 'local-fixture'}

    def initial_d4(self, target, fields, update, cancelled, *, limit=POLICY['review_limit']):
        result = self.initial(target, ' '.join(fields.values()), update, cancelled, limit=limit)
        result['d4_profile'] = {'fields': fields}
        return result

    def initial(self, target, query, update, cancelled, *, limit=POLICY['review_limit']):
        candidates=[dict(company(g), review_rank=g-1) for g in range(2,2+limit)]
        return {'target':company(target),'target_evidence':[],'candidates':candidates,
                'full_rankings':{},'question_en':query,'retrieval_source':'fixture'}

    def review_peer(self, candidate, specification, *args):
        gvkey=candidate['gvkey']
        self.calls.append(gvkey)
        self.specifications.append(specification)
        if self.fail:
            raise RuntimeError('offline')
        matched=self.counts.get(gvkey,0)
        decision={3:'keep',2:'reserve',1:'reserve',0:'exclude'}[matched]
        return {'decision':decision,'matched_criteria':matched,'total_criteria':3,'reason_en':'Cited assessment.',
                'output_language':'en','validation_warnings':[]}


class BoundedPeerFlowTests(unittest.TestCase):
    def test_fixed_d4_dispatches_to_hpc_profile_and_fieldwise_retrieval(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = FakeEngine({2: 3})
            jobs = ChatJobs(engine, folder)
            try:
                with patch.object(jobs.executor, 'submit'):
                    identifier = jobs.create({'target': 1, 'benchmark': 'd4'})
                with patch.object(engine, 'prepare_chat_question') as custom, \
                     patch.object(engine, 'prepare_d4_question', wraps=engine.prepare_d4_question) as prepare, \
                     patch.object(engine, 'initial_d4', wraps=engine.initial_d4) as retrieve:
                    jobs.run(identifier)
                saved = jobs.snapshot(identifier)
                self.assertEqual(saved['state'], 'complete')
                custom.assert_not_called()
                prepare.assert_called_once_with(1, D4_QUESTION)
                self.assertEqual(retrieve.call_count, 1)
                self.assertEqual(saved['result']['d4_profile']['model'], 'local-fixture')
                self.assertEqual(saved['reviewed'], 20)
            finally:
                jobs.executor.shutdown(wait=True)

    def test_uncached_company_runs_live_with_the_same_d4_question(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = FakeEngine({2: 3})
            archived = SimpleNamespace(targets={99}, question=D4_QUESTION)
            jobs = ChatJobs(engine, folder, d4_snapshot=archived)
            try:
                with patch.object(jobs.executor, 'submit'):
                    identifier = jobs.create({'target': 1, 'benchmark': 'd4_clean'})
                jobs.run(identifier)
                job = jobs.snapshot(identifier)
                self.assertEqual(job['state'], 'complete')
                self.assertEqual(job['request']['benchmark'], 'd4')
                self.assertEqual(job['request']['question'], D4_QUESTION)
                self.assertTrue(job['request']['llm_rewrite'])
                self.assertEqual(job['reviewed'], 20)
                self.assertEqual(job['result']['peers'][0]['gvkey'], 2)
            finally:
                jobs.executor.shutdown(wait=True)

    def test_saved_d4_targets_keep_the_archive_route(self):
        with tempfile.TemporaryDirectory() as folder:
            archived = SimpleNamespace(targets={1}, question=D4_QUESTION)
            jobs = ChatJobs(FakeEngine(), folder, d4_snapshot=archived)
            try:
                with patch.object(jobs.executor, 'submit'):
                    identifier = jobs.create({'target': 1, 'benchmark': 'd4_clean'})
                self.assertEqual(jobs.snapshot(identifier)['request']['benchmark'], 'd4_clean')
            finally:
                jobs.executor.shutdown(wait=True)

    def test_top_k_controls_the_shortlist_in_both_modes(self):
        for review in (False, True):
            with self.subTest(review=review), tempfile.TemporaryDirectory() as folder:
                engine = FakeEngine({g: 3 for g in range(2, 32)})
                jobs = ChatJobs(engine, folder)
                try:
                    data = {'target': 1, 'question': 'Water meters', 'llm_rewrite': False,
                            'do_llm': review, 'top_k': 17}
                    with patch.object(jobs.executor, 'submit'):
                        identifier = jobs.create(data)
                    jobs.run(identifier)
                    job = jobs.snapshot(identifier)
                    result = job['result']
                    self.assertEqual(job['state'], 'complete')
                    self.assertEqual(job['request']['review_k'], 17)
                    self.assertEqual(len(result['candidates']), 17)
                    self.assertEqual(len(result['peers']), 10 if review else 17)
                    self.assertEqual(job['reviewed'], 17 if review else 0)
                    with self.assertRaisesRegex(ValueError, 'Top K'):
                        jobs.create(dict(data, top_k=101))
                finally:
                    jobs.executor.shutdown(wait=True)

    def test_rewrite_and_final_review_are_independent(self):
        for rewrite in (False, True):
            for review in (False, True):
                with self.subTest(rewrite=rewrite, review=review), tempfile.TemporaryDirectory() as folder:
                    engine = FakeEngine({2: 3})
                    jobs = ChatJobs(engine, folder)
                    try:
                        with patch.object(jobs.executor, 'submit'):
                            identifier = jobs.create({'target': 1, 'question': 'Which firms sell water meters?',
                                                      'criteria': 'Require hardware sales.',
                                                      'llm_rewrite': rewrite, 'do_llm': review})
                        with patch.object(engine, 'prepare_chat_question', wraps=engine.prepare_chat_question) as prepare, \
                             patch.object(engine, 'llm_health', wraps=engine.llm_health) as health:
                            jobs.run(identifier)
                        saved = jobs.snapshot(identifier)
                        result = saved['result']
                        self.assertEqual(saved['state'], 'complete')
                        self.assertIs(saved['request']['llm_rewrite'], rewrite)
                        self.assertIs(saved['request']['do_llm'], review)
                        self.assertEqual(health.call_count, int(rewrite or review))
                        self.assertEqual(prepare.call_count, int(rewrite))
                        self.assertEqual(saved['reviewed'], 20 if review else 0)
                        self.assertEqual(len(result['candidates']), 20 if review else 10)
                        if review:
                            self.assertEqual([c['gvkey'] for c in result['peers']], [2])
                        else:
                            self.assertEqual(engine.calls, [])
                            self.assertEqual([c['gvkey'] for c in result['peers']], list(range(2, 12)))
                            self.assertTrue(all(c['match_tier'] == 'unreviewed' for c in result['peers']))
                            self.assertIs(jobs.english_view(saved), saved)
                        if not rewrite:
                            self.assertEqual(result['question_en'], 'Which firms sell water meters?\nRequire hardware sales.')
                            self.assertIsNone(result['question_preparation'])
                    finally:
                        jobs.executor.shutdown(wait=True)

    def test_d4_benchmark_uses_fixed_question_and_ignores_custom_criteria(self):
        with tempfile.TemporaryDirectory() as folder:
            jobs=ChatJobs(FakeEngine(),folder)
            try:
                with patch.object(jobs.executor,'submit'):
                    identifier=jobs.create({'target':1,'benchmark':'d4','question':'Custom question',
                                            'criteria':'Custom criteria'})
                request=jobs.snapshot(identifier)['request']
                self.assertEqual(request['benchmark'],'d4')
                self.assertEqual(request['question'],D4_QUESTION)
                self.assertEqual(request['criteria'],'')
                self.assertEqual(json.loads((Path(folder)/identifier/'request.json').read_text())['benchmark'],'d4')
            finally:
                jobs.executor.shutdown(wait=True)

    def test_applies_top_k_after_full_corpus_ranking(self):
        engine = object.__new__(FullUniverseChatEngine)
        engine.indices = {'semantic': {'business': SimpleNamespace(hash='index')}}
        engine.manifest_hash = 'manifest'
        engine.company = company
        engine.rank_companies = Mock(return_value=([3, 2, 4], [.9, .8, .7], None, {}, []))
        engine.evidence_bundle = Mock(return_value=[])
        cancelled = lambda: False

        result = engine.initial(1, 'Question', Mock(), cancelled, limit=1)

        engine.rank_companies.assert_called_once_with(1, 'Question', cancelled)
        self.assertEqual(result['ranked_company_count'], 3)
        self.assertEqual(result['full_rankings']['semantic_cap2'], [3, 2, 4])
        self.assertEqual([candidate['gvkey'] for candidate in result['candidates']], [3])
        self.assertFalse(result['saved_question_key'])

    def execute(self, engine, questions=('Question',)):
        snapshots=[]
        with tempfile.TemporaryDirectory() as folder:
            jobs=ChatJobs(engine,folder)
            try:
                for question in questions:
                    identifier=jobs.create({'target':1,'question':question,'review_k':100,'recall_k':100})
                    deadline=time.monotonic()+5
                    while time.monotonic()<deadline:
                        value=jobs.snapshot(identifier)
                        if value['state'] in ('complete','failed','cancelled'):
                            break
                        time.sleep(.005)
                    self.assertIn(value['state'],('complete','failed','cancelled'))
                    snapshots.append(value)
            finally:
                jobs.executor.shutdown(wait=True)
        return snapshots

    def test_ranks_by_evidence_count_then_shortlist_and_caps_at_ten(self):
        counts={g:1 for g in range(2,22)}
        counts.update({20:3,21:2,5:2})
        engine=FakeEngine(counts)
        job,=self.execute(engine)
        self.assertEqual(engine.calls,list(range(2,22)))
        self.assertEqual(job['reviewed'],20)
        self.assertEqual([c['gvkey'] for c in job['result']['peers']],[20,5,21,2,3,4,6,7,8,9])
        self.assertEqual(job['result']['screening_summary'],dict(kept=1,reserved=19,excluded=0,uncertain=0,pending=0))
        self.assertEqual(job['result']['supported_count'],20)

    def test_returns_partial_matches_when_no_company_meets_every_criterion(self):
        job,=self.execute(FakeEngine({3:1,6:2,20:1}))
        self.assertEqual([c['gvkey'] for c in job['result']['peers']],[6,3,20])
        self.assertEqual(job['result']['screening_summary']['excluded'],17)
        self.assertEqual(job['result']['stop_reason'],'shortlist_reviewed')
        self.assertEqual(job['state'],'complete')

    def test_transport_failure_is_incomplete_not_no_peers(self):
        engine=FakeEngine(fail=True)
        job,=self.execute(engine)
        self.assertEqual(engine.calls,[2,3])
        self.assertEqual(job['state'],'failed')
        self.assertEqual(job['result']['stop_reason'],'error')

    def test_equivalent_wording_keeps_review_inputs_and_results_stable(self):
        short='Which companies are most comparable to this company in what they sell, who buys it, and how they make money?'
        full=short+' Use 10-K evidence to explain the key similarities and differences, and say whether each match applies to the whole company or just one business line.'
        variants=(full, short+' Use 10-K evidence', short, short.replace('most ', '', 1))
        engine=FakeEngine({2:3,5:2})
        jobs=self.execute(engine,variants)
        self.assertEqual({j['result']['question_en'] for j in jobs},{variants[-1]})
        self.assertEqual(engine.calls,list(range(2,22)))
        for job in jobs:
            self.assertEqual([c['gvkey'] for c in job['result']['peers']],[2,5])
        self.assertTrue(jobs[0]['result']['question_specification']['reporting_preferences'])
        self.assertFalse(jobs[-1]['result']['question_specification']['reporting_preferences'])
        self.assertTrue(all(c['review']['cache_hit'] for c in jobs[-1]['result']['candidates']))

    def test_business_requirements_are_sent_to_model_and_scope_words_preserved(self):
        topic='Which companies are most comparable in smart meters for water utilities, but only for that business line?'
        additional='Require AMI or AMR and recurring software revenue.'
        call=Mock(return_value=({'business_line':'Smart meters',
            'retrieval_query':'smart water meters sold to water utilities','criteria':['AMI or AMR','Recurring revenue'],
            'reporting_preferences':[]},{}))
        spec,_=prepare_criteria(call,topic,additional,company(1),'Target filing')
        payload=json.loads(call.call_args.args[1])
        self.assertIn('only for that business line',payload['business_question'])
        self.assertEqual(payload['additional_criteria'],additional)
        self.assertNotIn('target_business_excerpt',payload)
        self.assertNotIn('criterion_mode',spec)
        self.assertEqual(spec['criteria'],['AMI or AMR','Recurring revenue'])
        self.assertEqual(spec['scope'],'business_line')

    def test_broad_company_comparison_has_one_check_per_dimension(self):
        response={'products':'Sells meters and software.', 'customers':'Utilities use them for billing.',
                  'revenue_model':'Sells hardware and licenses software.', 'retrieval_query':'utility smart meters'}
        call=Mock(return_value=(response,{}))
        query='Which companies are comparable to this company in what they sell, who buys it, and how they make money?'
        spec,_=prepare_criteria(call,query,'',company(1),'Target filing')
        self.assertEqual([criterion.split(' — ')[0] for criterion in spec['criteria']],
                         ['Products and services','Customers and use cases','Revenue model'])
        self.assertEqual(spec['scope'],'company')
        self.assertEqual(spec['criterion_mode'],'profile_overlap')

    def test_unsupported_positive_citation_does_not_add_a_point(self):
        spec={'scope':'company','scope_detail':'','criteria':['Products','Buyers','Revenue']}
        response={'checks':{
            'C1':{'status':'met','reason':'Both supply meters.','target_ids':['T1'],'candidate_ids':['E1']},
            'C2':{'status':'met','reason':'Unsupported.','target_ids':['T1'],'candidate_ids':['invented']},
            'C3':{'status':'insufficient_evidence','reason':'No revenue breakdown.','target_ids':[],'candidate_ids':[]}},
            'overlap_scope':'business_line','business_line':'Water metering','similarity':'Meters.','difference':'Revenue unclear.'}
        target=[{'id':'T1','section':'Business','text':'Sells meters.'}]
        candidate=[{'id':'E1','section':'Business','text':'Sells utility meters.'}]
        review=review_criteria(Mock(return_value=(response,{})),spec,company(1),company(2),target,candidate)
        self.assertEqual(review['matched_criteria'],1)
        self.assertEqual(review['decision'],'reserve')
        self.assertEqual([c['status'] for c in review['criterion_checks']],
                         ['met','insufficient_evidence','insufficient_evidence'])
        self.assertEqual(review['citations']['candidate'],candidate)

    def test_broad_comparison_keeps_a_supported_business_line_as_partial(self):
        spec={'scope':'company','scope_detail':'','criterion_mode':'profile_overlap',
              'criteria':['Products','Buyers','Revenue']}
        response={'checks': {key: {'status':'met','reason':'Both sell utility meters.',
            'target_ids':['T1'],'candidate_ids':['E1']} for key in ('C1','C2','C3')},
            'overlap_scope':'business_line','business_line':'Water metering',
            'similarity':'Both sell utility meters.','difference':'Other businesses differ.'}
        target=[{'id':'T1','section':'Business','text':'Sells meters.'}]
        candidate=[{'id':'E1','section':'Business','text':'Sells utility meters.'}]
        call=Mock(return_value=(response,{}))
        review=review_criteria(call,spec,company(1),company(2),target,candidate)
        self.assertIn('An evidenced core overlap',call.call_args.args[0])
        self.assertIn('separate, stand-alone explanation',call.call_args.args[0])
        self.assertIn('For Products',call.call_args.args[0])
        self.assertIn('For Customers',call.call_args.args[0])
        self.assertIn('For Revenue model',call.call_args.args[0])
        self.assertEqual(review['matched_criteria'],3)
        self.assertEqual(review['decision'],'reserve')

    def test_exact_source_sentence_offsets_and_ids_are_preserved(self):
        text='We make meters. Our meters connect to networks.'
        evidence=[{'id':'E0','text':text,'start':100,'end':100+len(text),'section':'business','section_name':'Business','source_sha256':'abc'}]
        before=copy.deepcopy(evidence);quotes=cited_sentences(evidence,2)
        self.assertEqual(evidence,before);self.assertTrue(quotes)
        for quote in quotes:
            self.assertEqual(text[quote['start']-100:quote['end']-100],quote['text'])
            self.assertTrue(quote['id'].startswith('E0S'))

    def test_broad_comparison_sources_actual_products_and_sales_from_both_sections(self):
        engine=object.__new__(ChatEngine)
        two_sections={section:Mock(rows={2:{}}) for section in ('business','mda')}
        engine.indices={'semantic':two_sections}
        documents={'business':'We design and sell graphics processors for engineers and data centers. '
                   'We will offer a new high-performance service for cloud customers next year.',
                   'mda':'We generate revenue primarily from sales of graphics processors to equipment makers.'}
        engine.source=Mock(side_effect=lambda g,section:(documents[section],'source-hash'))
        evidence=engine.profile_evidence(2,'graphics processors for data centers',
            ('Products — Graphics processors','Customers — equipment makers','Revenue model — chip sales'),'E')
        self.assertEqual({row['section'] for row in evidence},{'Business','MD&A'})
        for row in evidence:
            section='business' if row['section']=='Business' else 'mda'
            self.assertEqual(row['text'],documents[section][row['start']:row['end']])
            self.assertNotIn('will offer',row['text'])

    def test_english_view_preserves_decisions_scores_sources_and_original_record(self):
        engine=FakeEngine()
        engine.translate_reviews=Mock(return_value=({'2':{'similarity_en':'Both supply meters.',
            'difference_en':'Differences are not established.','reason_en':'Supported by the excerpts.',
            'decision':'exclude','relevance_score':0}},{}))
        candidate=company(2);candidate['review']={'decision':'keep','relevance_score':90,
            'similarity_zh':'双方提供计量设备。','difference_zh':'差异未确认。','description_zh':'原文支持。',
            'citations':{'candidate':[{'id':'E0S1','text':'We supply meters.'}],'target':[]}}
        snapshot={'state':'complete','result':{'peers':[copy.deepcopy(candidate)],'candidates':[candidate]}}
        original=copy.deepcopy(snapshot)
        with tempfile.TemporaryDirectory() as folder:
            jobs=ChatJobs(engine,folder)
            try:
                view=jobs.english_view(snapshot,generate=True)
                self.assertEqual(snapshot,original)
                review=view['result']['peers'][0]['review']
                self.assertEqual(review['decision'],'keep');self.assertEqual(review['relevance_score'],90)
                self.assertEqual(review['citations'],candidate['review']['citations'])
                self.assertEqual(review['similarity_en'],'Both supply meters.')
                self.assertEqual(jobs.english_view(snapshot),view)
                engine.translate_reviews.assert_called_once()
            finally:jobs.executor.shutdown(wait=True)


if __name__=='__main__':unittest.main()
