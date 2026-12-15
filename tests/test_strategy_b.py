import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock
import zipfile

import numpy as np

from peer_lab.strategy_b import load_tnic, nominate, retrieve_b, semantic_order
from scripts.prepare_tnic import prepare


class StrategyBTests(unittest.TestCase):
    def engine(self):
        companies={g:{'gvkey':g,'sic3':'123' if g<=61 else '999'} for g in range(1,101)}
        engine=SimpleNamespace(companies=companies,tnic_peers={},tnic_status={'available':False},manifest_hash='manifest')
        engine.baseline_scores=lambda target,method:{g:float(g) for g in companies if g!=target}
        engine.encode=lambda question:np.array([1.,0.])
        engine.anchors=lambda *args:({s:np.array([1.,0.]) for s in ('business','risk','mda')},[])
        engine.company=lambda g:companies[g]
        engine.evidence_bundle=lambda *args:[]
        return engine

    def test_complete_sic_group_and_top30_routes_union_without_truncation(self):
        engine=self.engine();engine.tnic_peers={1:[{'gvkey':65,'score':.5}]}
        routes,sic,pool=nominate(engine,1)
        self.assertEqual(len(routes['tfidf']),30);self.assertEqual(len(routes['dense']),30)
        self.assertEqual(sic,list(range(2,62)))
        self.assertEqual(pool,sorted(set(range(2,62))|{65}|set(range(71,101))))
        self.assertNotIn(1,pool)

    def test_scoring_reads_only_pool_and_respects_source_caps_and_missing_sources(self):
        engine=self.engine()
        def index(values):
            return SimpleNamespace(rows=values,hash='hash',vectors=Mock(side_effect=lambda g:np.array([[v,0.] for v in values[g]])))
        engine.indices={'semantic':{
            'business':index({1:[1],2:[1,.9,.8,.7],3:[.5,.4,.3]}),
            'risk':index({2:[.6,.5,.4]}),'mda':index({2:[.3,.2]})}}
        order,scores,*_=semantic_order(engine,1,'Question',[3,2,2,1],Mock(),lambda:False)
        self.assertEqual(order,[2,3])
        self.assertAlmostEqual(scores[2],np.mean([1,.9,.6,.5,.3]))
        self.assertAlmostEqual(scores[3],.45) # available2 only; no fabricated zeros
        for index in engine.indices['semantic'].values():
            self.assertTrue({call.args[0] for call in index.vectors.call_args_list}<={2,3})

    def test_rerank_has_deterministic_ties_and_nested_prefixes(self):
        engine=self.engine()
        index=SimpleNamespace(rows=engine.companies,hash='hash',vectors=lambda g:np.array([[.5,0.]]))
        engine.indices={'semantic':{s:index for s in ('business','risk','mda')}}
        results=[retrieve_b(engine,1,'Question',k,Mock(),lambda:False) for k in (10,20,30,50)]
        self.assertEqual([r['union_count'] for r in results],[90]*4)
        self.assertEqual(results[0]['retrieval_order'],sorted(set(range(2,62))|set(range(71,101))))
        for k,r in zip((10,20,30,50),results):
            self.assertEqual([c['gvkey'] for c in r['candidates']],results[-1]['retrieval_order'][:k])
            self.assertTrue(all(c['rrf_score'] is None for c in r['candidates']))

    def test_tnic_filters_cohort_before_top30_and_validates_identity(self):
        with tempfile.TemporaryDirectory() as root:
            root=Path(root);manifest=root/'manifest.json';archive=root/'tnic.zip';output=root/'tnic_top30.json'
            companies=dict.fromkeys(range(1,35));manifest.write_text(json.dumps({'candidates':[{'gvkey':g} for g in companies]}))
            text='year\tgvkey1\tgvkey2\tscore\n2023\t1\t999\t999\n2023\t1\t1\t999\n2022\t1\t2\t999\n'
            text+='2023\t1\t2\t\n2023\t1\t3\t.\n'
            text+=''.join(f'2023\t1\t{g}\t0.5\n' for g in range(2,35))
            with zipfile.ZipFile(archive,'w') as z:z.writestr('tnic3_data.txt',text)
            artifact=prepare(archive,manifest,output)
            rows,status=load_tnic(output,companies,artifact['candidate_manifest_sha256'])
            self.assertEqual([r['gvkey'] for r in rows[1]],list(range(2,32)))
            self.assertEqual(rows[2],[]);self.assertTrue(status['available'])
            with self.assertRaisesRegex(ValueError,'manifest mismatch'):load_tnic(output,companies,'wrong')
            self.assertFalse(load_tnic(root/'absent',companies,'wrong')[1]['available'])
            artifact['peers']['1'][0]['gvkey']=1;output.write_text(json.dumps(artifact))
            with self.assertRaisesRegex(ValueError,'Invalid TNIC'):load_tnic(output,companies,artifact['candidate_manifest_sha256'])


if __name__=='__main__':unittest.main()
