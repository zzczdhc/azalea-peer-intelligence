"""Rank the full filing corpus with the three-source Semantic Top5 cap2 score."""
from errno import EEXIST, ENOTEMPTY
from functools import cached_property
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from .chat_engine import CHAT_PROTOCOL, POLICY as REVIEW_POLICY, ChatEngine
from .engine import Cancelled, SECTIONS
from .text_evidence import complete_sentence_span


STRATEGY = 'full-universe-semantic-top5-cap2'
POLICY = {key: REVIEW_POLICY[key] for key in ('review_limit', 'result_cap')}


class PackedSemantic:
    """Memory-map one contiguous array per section, keyed by the source indexes."""

    def __init__(self, engine, cache_root):
        self.companies = np.array(sorted(engine.companies), dtype=np.int64)
        self.positions = {g: i for i, g in enumerate(self.companies.tolist())}
        indexes = [engine.indices['semantic'][section] for section in SECTIONS]
        offsets = [
            np.concatenate(([0], np.cumsum([index.rows.get(g, {}).get('chunks', 0)
                                             for g in self.companies])))
            for index in indexes
        ]
        key = sha256(':'.join([engine.manifest_hash, *(index.hash for index in indexes)]).encode()).hexdigest()
        folder = cache_root / f'float64-v1-{key}'
        if not folder.is_dir():
            cache_root.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=cache_root) as scratch:
                staging = Path(scratch) / 'sections'
                staging.mkdir()
                for section, index, starts in zip(SECTIONS, indexes, offsets):
                    array = np.lib.format.open_memmap(
                        staging / f'{section}.npy', mode='w+', dtype=np.float64,
                        shape=(int(starts[-1]), 768),
                    )
                    for gvkey, start, end in zip(self.companies, starts[:-1], starts[1:]):
                        if end > start:
                            array[start:end] = index.vectors(int(gvkey))
                    array.flush()
                    del array
                try:
                    staging.rename(folder)
                except OSError as error:
                    if error.errno not in (EEXIST, ENOTEMPTY) or not folder.is_dir():
                        raise
        self.sections = {}
        for section, starts in zip(SECTIONS, offsets):
            matrix = np.load(folder / f'{section}.npy', mmap_mode='r', allow_pickle=False)
            if matrix.shape != (starts[-1], 768) or matrix.dtype != np.float64:
                raise ValueError(f'Packed Semantic index does not match the {section} manifest.')
            self.sections[section] = matrix, starts

    def rank(self, target, query, anchors, cancelled):
        excluded = self.positions[target]
        ids = np.delete(self.companies, excluded)
        source_scores = np.full((len(ids), len(SECTIONS) * 2), -np.inf)
        for i, section in enumerate(SECTIONS):
            if cancelled():
                raise Cancelled()
            matrix, offsets = self.sections[section]
            begin, end = offsets[excluded:excluded + 2]
            queries = np.column_stack((query, anchors[section]))
            cosines = np.concatenate((matrix[:begin] @ queries, matrix[end:] @ queries))
            values = .7 * cosines[:, 0] + .3 * cosines[:, 1]
            lengths = np.delete(np.diff(offsets), excluded)
            bounds = np.concatenate(([0], np.cumsum(lengths)))
            for j, (start, stop) in enumerate(zip(bounds[:-1], bounds[1:])):
                count = min(2, stop - start)
                if count:
                    source_scores[j, 2*i:2*i+count] = np.partition(values[start:stop], -count)[-count:]
        best = np.sort(source_scores, axis=1)[:, -5:][:, ::-1]
        present = np.isfinite(best)
        counts = present.sum(axis=1)
        if not counts.all():
            raise ValueError('A company in the Semantic index has no usable passages.')
        scores = np.sum(best, axis=1, where=present) / counts
        order = np.lexsort((ids, -scores))
        return ids[order].tolist(), scores[order].tolist()

    def rank_fields(self, target, queries, cancelled):
        """HPC D4: Top5 cap2 per profile field, then equal-average the fields."""
        excluded = self.positions[target]
        ids = np.delete(self.companies, excluded)
        nfields = queries.shape[1]
        source_scores = np.full((len(ids), len(SECTIONS) * 2, nfields), -np.inf)
        for i, section in enumerate(SECTIONS):
            if cancelled():
                raise Cancelled()
            matrix, offsets = self.sections[section]
            begin, end = offsets[excluded:excluded + 2]
            own = matrix[begin:end]
            anchors = own[np.argmax(own @ queries, axis=0)].T if len(own) else queries
            cosines = matrix @ np.column_stack((queries, anchors))
            values = .7 * cosines[:, :nfields] + .3 * cosines[:, nfields:]
            values = np.concatenate((values[:begin], values[end:]))
            lengths = np.delete(np.diff(offsets), excluded)
            bounds = np.concatenate(([0], np.cumsum(lengths)))
            for j, (start, stop) in enumerate(zip(bounds[:-1], bounds[1:])):
                count = min(2, stop - start)
                if count:
                    source_scores[j, 2*i:2*i+count] = np.partition(values[start:stop], -count, axis=0)[-count:]
        best = np.sort(source_scores, axis=1)[:, -5:]
        present = np.isfinite(best)
        counts = present.sum(axis=1)
        if not counts.all():
            raise ValueError('A company has no usable passages for a D4 profile field.')
        field_scores = np.sum(best, axis=1, where=present) / counts
        scores = field_scores.mean(axis=1)
        order = np.lexsort((ids, -scores))
        return ids[order].tolist(), scores[order].tolist(), field_scores[order].tolist()


class FullUniverseChatEngine(ChatEngine):
    """Use full-universe retrieval while sharing the question and review implementation."""

    @cached_property
    def packed_semantic(self):
        return PackedSemantic(self, self.workspace / 'outputs/peer-chat/packed-semantic')

    def rank_companies(self, target, question, cancelled):
        query = self.encode(question)
        anchors, displayed = self.anchors(target, query, 'semantic')
        order, scores = self.packed_semantic.rank(target, query, anchors, cancelled)
        return order, scores, query, anchors, displayed

    def prepare_d4_question(self, target, question):
        from .d4_live import prepare_profile
        return prepare_profile(self, target, question)

    def initial_d4(self, target, fields, update, cancelled, *, limit=POLICY['review_limit']):
        from .d4_live import initial
        return initial(self, target, fields, update, cancelled, limit=limit)

    def retrieval_excerpt(self, gvkey, hit):
        section = hit['section']
        index = self.indices['semantic'][section]
        chunks, text = index.document(gvkey)
        chunk = chunks[hit['chunk_index']]
        chunk_start, chunk_end = chunk['start'], chunk['end']
        start, end = complete_sentence_span(text, chunk_start, chunk_end)
        return dict(hit, start=start, end=end, text=text[start:end],
                    chunk_start=chunk_start, chunk_end=chunk_end,
                    source_url=f'/api/source?gvkey={gvkey}&section={section}&start={start}&end={end}')

    def initial(self, target, question, update, cancelled, *, limit=POLICY['review_limit']):
        if cancelled():
            raise Cancelled()
        update('Ranking companies across the full filing corpus…')
        order, scores, query, anchors, displayed = self.rank_companies(target, question, cancelled)
        candidates = []
        for rank, (gvkey, score) in enumerate(zip(order[:limit], scores[:limit]), 1):
            if cancelled():
                raise Cancelled()
            candidates.append(dict(self.company(gvkey), retrieval_rank=rank, review_rank=rank,
                                   semantic_score=score, evidence=self.evidence_bundle(gvkey, query, anchors),
                                   review=None, round=1))
        return {
            'strategy': STRATEGY, 'protocol': CHAT_PROTOCOL,
            'target': self.company(target), 'question_en': question, 'candidates': candidates,
            'target_evidence': self.evidence_bundle(target, query, anchors, 'T'),
            'anchors': {'semantic': displayed}, 'full_rankings': {'semantic_cap2': order},
            'ranked_company_count': len(order), 'review_k': limit, 'saved_question_key': False,
            'retrieval_source': 'Full-universe Semantic Top 5 cap 2 ranking',
            'manifest_sha256': self.manifest_hash,
            'index_hashes': {section: index.hash for section, index in self.indices['semantic'].items()},
        }
