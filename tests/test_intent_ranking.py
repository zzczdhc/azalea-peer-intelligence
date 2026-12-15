import copy
import json
from pathlib import Path
import tempfile
import unittest

from peer_lab.intent_ranking import VERSION, load_intent_rankings, select_intent_order


class IntentRankingTests(unittest.TestCase):
    def test_explicit_intent_selects_the_correct_frozen_ranker(self):
        self.assertEqual(select_intent_order('coverage',[2,3],[3,2]),[2,3])
        self.assertEqual(select_intent_order('top10',[2,3],[3,2]),[3,2])
        with self.assertRaises(ValueError):select_intent_order('guess',[],[])

    def test_loading_checks_corpus_identity_and_complete_unique_orders(self):
        fixture={'version':VERSION,'candidate_count':3,'index_hashes':{'business':'hash'},
            'cases':[{'target':1,'question':'Original question','intent':'coverage',
                      'order':[3,2],'supplement_order':[2]}]}
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'intent_rankings.json'
            self.assertEqual(load_intent_rankings(path,{1,2,3},{'business':'hash'}),{})
            path.write_text(json.dumps(fixture))
            self.assertEqual(load_intent_rankings(path,{1,2,3},{'business':'hash'})[(1,'original question')]['order'],[3,2])
            for change in ('hash','missing','duplicate','self','supplement','intent','duplicate_case','version'):
                with self.subTest(change=change):
                    bad=copy.deepcopy(fixture);case=bad['cases'][0]
                    if change=='hash':bad['index_hashes']['business']='different'
                    elif change=='missing':case['order']=[2]
                    elif change=='duplicate':case['order']=[2,2]
                    elif change=='self':case['order']=[1,2]
                    elif change=='supplement':case['supplement_order']=[9]
                    elif change=='intent':case['intent']='inferred'
                    elif change=='duplicate_case':bad['cases'].append(copy.deepcopy(case))
                    elif change=='version':bad['version']='unknown'
                    path.write_text(json.dumps(bad))
                    with self.assertRaises(ValueError):load_intent_rankings(path,{1,2,3},{'business':'hash'})
