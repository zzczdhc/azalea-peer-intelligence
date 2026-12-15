import unittest
import sqlite3
import json
from baseline.overlap import overlap_result, partition_sets

class Overlap(unittest.TestCase):
    def test_four_method_regions_are_exact_disjoint_and_complete(self):
        sets=dict(tnic={1,2,3},sic={2,3,4},financial={3,4,5},tfidf={3,5,6})
        r=partition_sets(sets)
        self.assertEqual(len(r),15)
        self.assertEqual(sum(x['count'] for x in r),6)
        self.assertEqual(next(x['gvkeys'] for x in r if len(x['members'])==4),[3])
        self.assertEqual(next(x['gvkeys'] for x in r if x['members']==['sic','financial']),[4])
        all_ids=[g for row in r for g in row['gvkeys']]
        self.assertEqual(len(all_ids),len(set(all_ids)))

    def test_empty_and_contained_sets(self):
        r=partition_sets(dict(a=set(),b={1}))
        self.assertEqual(sum(x['count'] for x in r),1)
        self.assertEqual(next(x['count'] for x in r if len(x['members'])==2),0)
        r=partition_sets(dict(a={1},b={1,2},c={1,2,3}))
        self.assertEqual(next(x['gvkeys'] for x in r if len(x['members'])==3),[1])

    def section_results(self):
        return {section:dict(available=True, section=section, section_label=label,
                             peers=[dict(gvkey=g) for g in ids])
                for section,label,ids in [('business','Business',[2,3]),
                                           ('risk','Risk Factors',[3,4]),('mda','MD&A',[3,5])]}

    def test_business_vs_risk_has_exact_shared_and_exclusive_members(self):
        with sqlite3.connect(':memory:') as db:
            db.execute('CREATE TABLE identities(gvkey INTEGER,name TEXT,ticker TEXT)')
            result=overlap_result(db,2023,1,3,['dense_business','dense_risk'],dense_results=self.section_results())
        self.assertEqual(result['intersection_count'],1)
        self.assertEqual(result['union_count'],3)
        self.assertEqual([s['label'] for s in result['sets']],['Business embedding','Risk Factors embedding'])
        regions={tuple(r['members']):[c['gvkey'] for c in r['companies']] for r in result['regions']}
        self.assertEqual(regions[('dense_business',)],[2])
        self.assertEqual(regions[('dense_risk',)],[4])
        self.assertEqual(regions[('dense_business','dense_risk')],[3])

    def test_three_sections_and_tnic_keep_all_exact_regions(self):
        with sqlite3.connect(':memory:') as db:
            db.executescript('CREATE TABLE identities(gvkey INTEGER,name TEXT,ticker TEXT);'
                             'CREATE TABLE firms(year INTEGER,gvkey INTEGER);'
                             'CREATE TABLE peers(year INTEGER,gvkey INTEGER,peer INTEGER,rank INTEGER);'
                             'INSERT INTO firms VALUES(2023,1);INSERT INTO peers VALUES(2023,1,3,1);')
            result=overlap_result(db,2023,1,3,['dense_business','dense_risk','dense_mda','tnic'],dense_results=self.section_results())
        self.assertEqual(len(result['regions']),15)
        self.assertEqual(result['intersection_count'],1)
        self.assertEqual(sum(r['count'] for r in result['regions']),result['union_count'])
        self.assertEqual(result['union_count'],4)

    def test_unavailable_section_is_not_replaced_with_another_section(self):
        sections=self.section_results();sections['risk']=dict(available=False,reason='No Risk text for this company.')
        with sqlite3.connect(':memory:') as db:
            result=overlap_result(db,2023,1,3,['dense_business','dense_risk'],dense_results=sections)
        self.assertFalse(result['available'])
        self.assertIn('Risk Factors embedding',result['reason'])

    def test_tfidf_overlap_uses_and_labels_business_when_risk_vectors_exist(self):
        with sqlite3.connect(':memory:') as db:
            db.execute('CREATE TABLE identities(gvkey INTEGER,name TEXT,ticker TEXT,cik INTEGER)')
            for table in ('text_vectors','risk_vectors'):
                db.execute(f'CREATE TABLE {table}(year INTEGER,gvkey INTEGER,vector TEXT,adsh TEXT,filed TEXT)')
                for g in range(1,13):
                    excluded=12 if table=='text_vectors' else 2
                    vector={'1':1} if g==excluded else {'0':1}
                    db.execute(f'INSERT INTO {table} VALUES(?,?,?,?,?)',
                               (2023,g,json.dumps(vector),'0000000001-23-000001','2023-03-01'))
            dense={'business':dict(available=True,peers=[dict(gvkey=2),dict(gvkey=12)])}
            result=overlap_result(db,2023,1,3,['tfidf','dense_business'],dense_results=dense)
        self.assertTrue(result['available'])
        self.assertEqual(result['sets'][0]['label'],'Business TF-IDF')
        self.assertEqual(result['sets'][0]['count'],10)
        self.assertEqual([c['gvkey'] for c in result['intersection']],[2])

    def test_fusion_uses_requested_weights_and_section_sets(self):
        import sqlite3
        from unittest.mock import patch
        from baseline.overlap import overlap_result
        with sqlite3.connect(':memory:') as db:
            db.execute('CREATE TABLE identities(gvkey INTEGER,name TEXT,ticker TEXT)')
            weights=dict(business=70,risk=0,mda=0,financial=30)
            with patch('baseline.overlap.text_neighbours',return_value=dict(available=True,peers=[dict(gvkey=2)])) as text,patch('baseline.overlap.fusion_result',return_value=dict(available=True,peers=[dict(gvkey=2),dict(gvkey=3)],weights=dict(business=.7,financial=.3))) as fusion:
                result=overlap_result(db,2023,1,3,['risk','mda','fusion'],weights=weights)
                fusion.assert_called_once_with(db,2023,1,weights)
                self.assertEqual([c.kwargs['section'] for c in text.call_args_list],['risk','mda'])
                self.assertEqual(result['intersection_count'],1)
                self.assertEqual(result['fusion_weights'],weights)
