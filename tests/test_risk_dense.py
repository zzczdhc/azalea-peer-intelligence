import math
import unittest
from scripts.hpc.risk_dense import chunks,normalize_mean
class RiskDenseTests(unittest.TestCase):
    def test_full_token_coverage_without_overlap(self):
        ids=list(range(1001));blocks=chunks(ids,480)
        self.assertEqual([len(b) for b in blocks],[480,480,41])
        self.assertEqual([t for b in blocks for t in b],ids)
    def test_content_weighted_pooling_and_l2(self):
        vector=normalize_mean([[1,0],[0,1]],[3,4])
        self.assertAlmostEqual(vector[0],.6);self.assertAlmostEqual(vector[1],.8);self.assertAlmostEqual(sum(x*x for x in vector),1)
    def test_invalid_pooling(self):
        for v,w in [([],[]),([[0,0]],[1]),([[1,0]],[0]),([[float('nan'),1]],[1])]:
            with self.assertRaises(ValueError):normalize_mean(v,w)
