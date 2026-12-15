from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

import numpy as np

from peer_lab.engine import SECTIONS
from peer_lab.full_semantic import FullUniverseChatEngine, PackedSemantic
from peer_lab.strategy_b import semantic_order


class PackedSemanticTests(TestCase):
    def test_display_expands_a_forced_split_and_retains_scored_chunk_offsets(self):
        text = 'An earlier sentence. Dr. Rao reported 2.5 million sales in the U.S. market. The next sentence.'
        chunk_start = text.index('reported')
        chunk_end = text.index('sales') + len('sales')
        engine = object.__new__(FullUniverseChatEngine)
        engine.indices = {'semantic': {'business': SimpleNamespace(
            document=lambda _: ([{'start': chunk_start, 'end': chunk_end}], text))}}
        match = {'section': 'business', 'chunk_index': 0, 'score': .71}
        excerpt = engine.retrieval_excerpt(42, match)
        self.assertEqual(excerpt['text'].strip(), 'Dr. Rao reported 2.5 million sales in the U.S. market.')
        self.assertEqual(excerpt['text'], text[excerpt['start']:excerpt['end']])
        self.assertEqual((excerpt['chunk_start'], excerpt['chunk_end']), (chunk_start, chunk_end))
        self.assertEqual(excerpt['score'], match['score'])

    def test_matches_original_scoring_and_reuses_packed_vectors(self):
        query = np.zeros(768)
        query[0] = 1
        inputs = [
            {1: [1], 2: [.9, .8, .7, .6], 3: [.4], 4: [.95, .5, .4]},
            {1: [1], 2: [.3, .3], 4: [.65, .58]},
            {1: [1], 2: [.5, .45, .1], 3: [.4], 4: [.52, .51]},
        ]
        sections = {}
        for section, rows in zip(SECTIONS, inputs):
            vectors = {g: np.array(weights)[:, None] * query[None, :] for g, weights in rows.items()}
            sections[section] = SimpleNamespace(
                rows={g: {'chunks': len(weights)} for g, weights in rows.items()},
                vectors=Mock(side_effect=vectors.__getitem__), hash=section,
            )
        anchors = dict.fromkeys(SECTIONS, query)
        engine = SimpleNamespace(
            companies=dict.fromkeys(range(1, 5)), manifest_hash='test',
            indices={'semantic': sections}, encode=lambda _: query,
            anchors=lambda *args: (anchors, []),
        )
        cancelled = lambda: False
        expected, expected_scores, *_ = semantic_order(engine, 1, 'question', range(1, 5), Mock(), cancelled)
        with TemporaryDirectory() as cache:
            packed = PackedSemantic(engine, Path(cache))
            order, scores = packed.rank(1, query, anchors, cancelled)
            self.assertEqual(order, expected)
            np.testing.assert_allclose(scores, [expected_scores[g] for g in expected], rtol=0, atol=1e-15)
            for index in sections.values():
                index.vectors.reset_mock()
            reopened = PackedSemantic(engine, Path(cache))
            self.assertEqual(reopened.rank(1, query, anchors, cancelled), (order, scores))
            for index in sections.values():
                index.vectors.assert_not_called()
