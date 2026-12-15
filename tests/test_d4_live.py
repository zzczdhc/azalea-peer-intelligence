import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from peer_lab.d4_live import FIELDS, MISSING, PROMPT_PATH, parse_profile, prepare_profile
from peer_lab.engine import PeerEngine, SECTIONS
from peer_lab.full_semantic import PackedSemantic


class LiveD4Tests(TestCase):
    def test_uses_exact_hpc_prompt_and_keeps_multi_business_paragraphs(self):
        self.assertEqual(hashlib.sha256(PROMPT_PATH.read_bytes()).hexdigest(),
                         'ab244de77eed3b41eb4b52d453d9721bbd3ba447a51dbaf96f2432e101c1232f')
        products = 'Publishes credit ratings and also supplies market data, analytics, commodity benchmarks, and engineering information to several distinct markets.'
        raw = f'Products and services\n{products}\n\nCustomers\nDebt issuers and investors.\n\nRevenue model\nIssuer rating fees and data subscriptions.'
        engine = SimpleNamespace(openai_client=None, token_count=Mock(return_value=1000),
                                 encode=Mock(return_value=np.ones(768)),
                                 call_llm_text=Mock(return_value=(raw, {'model': 'local-test'})))
        excerpt = [{'section': 'business', 'chunk_index': 12, 'text': 'Ratings is a credit rating provider.'}]
        with patch('peer_lab.d4_live.select_profile_chunks', return_value=excerpt):
            spec, receipt = prepare_profile(engine, 42, 'Compare this company.')
        self.assertEqual(spec['d4_fields']['Products and services'], products)
        self.assertIn('credit ratings', spec['criteria'][0])
        messages, limit = engine.call_llm_text.call_args.args
        self.assertEqual(limit, 900)
        self.assertEqual(messages, [{'role': 'user', 'content': PROMPT_PATH.read_text().replace(
            '{{question}}', 'Compare this company.').replace('{{filing_excerpt}}', '[business 12] ' + excerpt[0]['text'])}])
        self.assertEqual(receipt['excerpt_chunks'], excerpt)

    def test_missing_dimension_and_invalid_labels_are_explicit(self):
        raw = f'Products and services: Credit ratings.\nCustomers: Issuers.\nRevenue model: {MISSING}'
        self.assertEqual(parse_profile(raw)['Revenue model'], MISSING)
        with self.assertRaises(ValueError):
            parse_profile('Products: Credit ratings. Customers: Issuers.')

    def test_local_paragraph_transport_does_not_request_json(self):
        engine = object.__new__(PeerEngine)
        engine.openai_client = None
        engine.llm_url = 'http://localhost:8892'
        response = {'choices': [{'finish_reason': 'stop', 'message': {'content': 'Products and services: Ratings.'}}]}
        with patch('peer_lab.engine.urllib.request.urlopen', return_value=io.StringIO(json.dumps(response))) as send:
            text, _ = engine.call_llm_text([{'role': 'user', 'content': 'Three paragraphs.'}], 900)
        body = json.loads(send.call_args.args[0].data)
        self.assertNotIn('response_format', body)
        self.assertEqual(body['messages'], [{'role': 'user', 'content': 'Three paragraphs.'}])
        self.assertIn('Ratings', text)

    def test_fieldwise_ranking_matches_hpc_formula(self):
        rng = np.random.default_rng(17)
        queries = rng.normal(size=(768, 3))
        queries /= np.linalg.norm(queries, axis=0)
        sections = {}
        raw = {}
        for section in SECTIONS:
            raw[section] = {}
            for gvkey in (1, 2, 3, 4):
                if (section, gvkey) in (('mda', 1), ('risk', 4)):
                    continue
                vectors = rng.normal(size=(2 + gvkey, 768))
                vectors /= np.linalg.norm(vectors, axis=1)[:, None]
                raw[section][gvkey] = vectors
            sections[section] = SimpleNamespace(rows={g: {'chunks': len(v)} for g, v in raw[section].items()},
                vectors=raw[section].__getitem__, hash=section)
        # Independent scalar reference: each field has its own target anchors,
        # two passages per section, best five passages, then equal field weights.
        expected = {}
        for gvkey in (2, 3, 4):
            values = []
            for field in range(3):
                hits = []
                q = queries[:, field]
                for section in SECTIONS:
                    own = raw[section].get(1)
                    anchor = own[np.argmax(own @ q)] if own is not None else q
                    scores = [.7 * float(v @ q) + .3 * float(v @ anchor) for v in raw[section].get(gvkey, [])]
                    hits.extend(sorted(scores, reverse=True)[:2])
                best = sorted(hits, reverse=True)[:5]
                values.append(sum(best) / len(best))
            expected[gvkey] = values
        engine = SimpleNamespace(companies=dict.fromkeys((1, 2, 3, 4)), manifest_hash='fixture',
                                 indices={'semantic': sections})
        with TemporaryDirectory() as folder:
            packed = PackedSemantic(engine, Path(folder))
            order, scores, components = packed.rank_fields(1, queries, lambda: False)
        wanted = sorted(expected, key=lambda g: (-np.mean(expected[g]), g))
        self.assertEqual(order, wanted)
        np.testing.assert_allclose(components, [expected[g] for g in wanted], atol=1e-15)
        np.testing.assert_allclose(scores, [np.mean(expected[g]) for g in wanted], atol=1e-15)
