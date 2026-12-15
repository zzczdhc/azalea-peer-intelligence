"""Strategy B: company-level nomination, then question-aware chunk reranking."""
import math
import time

import numpy as np

from .engine import Cancelled, SECTIONS, cap_hits, digest, read_json

STRATEGY = 'B-company-recall-semantic-cap2-v1'
RECALL_K = 30
REVIEW_ORDER_POLICY = 'semantic-length-adjusted-v1'
REVIEW_SOURCE_WEIGHTS = (1., .5, 1.5)  # Business, Risk Factors, MD&A


def load_tnic(path, companies, manifest_hash):
    """An absent artifact disables TNIC; an incompatible one fails visibly."""
    if not path.exists():
        return {}, {'available': False, 'reason': 'Optional tnic_top30.json is absent; TNIC skipped.'}
    data = read_json(path)
    if (data.get('version') != 'tnic-top30-v1' or data.get('year') != 2023 or
            data.get('top_k') != RECALL_K or data.get('candidate_manifest_sha256') != manifest_hash):
        raise ValueError('TNIC artifact version, year or candidate manifest mismatch')
    rows = {int(g): values for g, values in data['peers'].items()}
    if rows.keys() != companies.keys():
        raise ValueError('TNIC artifact must include every cohort issuer, including empty lists')
    for g, peers in rows.items():
        ids = [p['gvkey'] for p in peers]
        if (len(ids) > RECALL_K or len(set(ids)) != len(ids) or g in ids or
                not set(ids) <= companies.keys() or
                any(isinstance(p['score'], bool) or not math.isfinite(p['score']) for p in peers) or
                peers != sorted(peers, key=lambda p: (-p['score'], p['gvkey']))):
            raise ValueError(f'Invalid TNIC nominations for {g}')
    return rows, {'available': True, 'year': 2023, 'artifact_sha256': digest(path),
                  'source_archive_sha256': data['source_archive_sha256']}


def nominate(engine, target):
    routes = {}
    for method in ('tfidf', 'dense'):
        scores = engine.baseline_scores(target, method)
        routes[method] = [{'gvkey': g, 'score': float(scores[g])}
                          for g in sorted(scores, key=lambda g: (-scores[g], g))[:RECALL_K]]
    routes['tnic'] = engine.tnic_peers.get(target, [])
    sic = engine.companies[target]['sic3']
    # SIC is a membership rule: no invented relevance rank, score or Top30 cut.
    sic_members = sorted(g for g, c in engine.companies.items() if g != target and c['sic3'] == sic)
    pool = set(sic_members)
    for rows in routes.values():
        pool.update(row['gvkey'] for row in rows)
    pool.discard(target)
    return routes, sic_members, sorted(pool)


def semantic_order(engine, target, question, ids, update, cancelled, *, section_hits=None):
    """Only score supplied issuers (and read target chunks for the anchors)."""
    q = engine.encode(question)
    anchors, displayed = engine.anchors(target, q, 'semantic')
    queries = {s: np.stack((q, anchors[s]), axis=1) for s in SECTIONS}
    ids = sorted(set(ids) - {target})
    scores = {}
    for number, g in enumerate(ids, 1):
        if cancelled():
            raise Cancelled()
        if number == 1 or number % 100 == 0:
            update(f'Scoring candidate passages: {number}/{len(ids)}', scan_done=number, scan_total=len(ids))
        hits = []
        for si, section in enumerate(SECTIONS):
            index = engine.indices['semantic'][section]
            if g not in index.rows:
                continue
            components = np.asarray(index.vectors(g), dtype=np.float64) @ queries[section]
            values = .7 * components[:, 0] + .3 * components[:, 1]
            # No source can contribute >2 chunks, so these six suffice for Top5.
            source_top = [(float(values[j]), si, int(j), float(components[j, 0]), float(components[j, 1]))
                          for j in np.argsort(-values, kind='stable')[:2]]
            hits.extend(source_top)
            if section_hits is not None and source_top:
                section_hits.setdefault(g, {})[si] = (len(values), source_top)
        chosen = cap_hits(hits)
        if not chosen:
            raise ValueError(f'No usable Semantic chunks for nominated issuer {g}')
        scores[g] = float(np.mean([h[0] for h in chosen]))
    order = sorted(scores, key=lambda g: (-scores[g], g))
    return order, scores, q, anchors, displayed


def length_adjusted_review_order(shortlist, section_hits):
    """Fit section length effects on the pool, then score only the original shortlist."""
    offsets = {}
    scales = []
    for si in range(len(SECTIONS)):
        rows = [(g, *sections[si]) for g, sections in section_hits.items() if si in sections]
        if not rows:
            scales.append(1.)
            continue
        lengths = np.log2([count for _, count, _ in rows])
        peaks = np.array([hits[0][0] for _, _, hits in rows])
        centered = lengths - lengths.mean()
        variance = np.dot(centered, centered)
        slope = max(0., np.dot(centered, peaks - peaks.mean()) / variance) if variance > 0 else 0.
        corrections = .5 * slope * centered
        offsets.update({(g, si): correction for (g, _, _), correction in zip(rows, corrections)})
        scales.append(max(.015, float((peaks - corrections).std())))

    priors = .5 * np.median(scales) * np.log(REVIEW_SOURCE_WEIGHTS)
    scores = {}
    for g in shortlist:
        adjusted = [(hit[0] - offsets[g, si], si)
                    for si, (_, hits) in section_hits[g].items() for hit in hits]
        selected = sorted(adjusted, key=lambda row: -(row[0] + priors[row[1]]))[:5]
        values, sources = zip(*selected)
        weights = [REVIEW_SOURCE_WEIGHTS[si] for si in sources]
        scores[g] = .7 * float(np.average(values, weights=weights)) + .3 * max(values)
    return sorted(shortlist, key=lambda g: (-scores[g], g)), scores


def retrieve_b(engine, target, question, limit, update, cancelled, *, rank_for_review=False, review_limit=None):
    if limit not in (10, 20, 30, 50):
        raise ValueError('Strategy B supports Top10, Top20, Top30 or Top50')
    started = time.monotonic()
    update('Nominating companies with TF-IDF, Business embedding, optional TNIC and SIC3…')
    routes, sic, pool = nominate(engine, target)
    section_hits = {} if rank_for_review else None
    order, scores, q, anchors, displayed = semantic_order(
        engine, target, question, pool, update, cancelled, section_hits=section_hits)
    shortlist = order[:limit]
    retrieval_ranks = {g: rank for rank, g in enumerate(shortlist, 1)}
    review_order, review_scores = shortlist, {}
    if rank_for_review:
        review_order, review_scores = length_adjusted_review_order(shortlist, section_hits)
    candidates = []
    for review_rank, g in enumerate(review_order[:review_limit], 1):
        if cancelled():
            raise Cancelled()
        rank = retrieval_ranks[g]
        channels = {name: {'rank': n, 'score': row['score']}
                    for name, rows in routes.items() for n, row in enumerate(rows, 1) if row['gvkey'] == g}
        candidates.append(dict(engine.company(g), retrieval_rank=rank, semantic_score=scores[g],
            # Compatibility alias for the shared UI's review/tie-break helpers; no RRF is computed.
            rrf_rank=rank, rrf_score=None, channels=channels, in_target_sic3=g in sic,
            evidence=engine.evidence_bundle(g, q, anchors), review=None, round=1))
        if rank_for_review:
            candidates[-1].update(review_rank=review_rank, review_priority_score=review_scores[g])
    result = {'strategy': STRATEGY, 'target': engine.company(target), 'question_en': question,
            'candidates': candidates, 'target_evidence': engine.evidence_bundle(target, q, anchors, 'T'),
            'anchors': {'semantic': displayed}, 'full_rankings': {'semantic_cap2': order},
            'retrieval_order': order, 'semantic_scores': scores, 'nominations': routes,
            'sic3_members': sic, 'sic_count': len(sic), 'union_count': len(pool),
            'recall_k': RECALL_K, 'review_k': limit if review_limit is None else review_limit, 'tnic': engine.tnic_status,
            'retrieval_source': 'Strategy B: company recall + SIC3, then Semantic Top5 cap2 reranking',
            'retrieval_seconds': time.monotonic() - started, 'manifest_sha256': engine.manifest_hash,
            'index_hashes': {s: index.hash for s, index in engine.indices['semantic'].items()}}
    if rank_for_review:
        result.update(review_order=review_order, review_order_policy=REVIEW_ORDER_POLICY,
                      retrieval_source='Company recall and SIC3 → Semantic Top5 cap2 shortlist → length-adjusted review order')
    return result
