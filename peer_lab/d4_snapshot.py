"""Adapt the completed legal-cleaning D4 experiment to the Peer Finder."""
import json
import tarfile


BENCHMARK = 'd4_clean'
AS_OF = '2023-12-29'
SHORTLIST = 20


class D4Snapshot:
    def __init__(self, folder):
        self.results = folder / 'hpc-62546-final' / 'results'
        status = json.loads((self.results.parent / 'status.json').read_bytes())
        settings = json.loads((folder / 'targets.json').read_bytes())
        self.targets = {row['gvkey'] for row in settings['targets']}
        if (status['stage'] != 'complete' or status['target_errors'] or status['invalid_outputs']
                or status['targets'] != len(self.targets)
                or status['attempted_pairs'] != len(self.targets) * SHORTLIST):
            raise ValueError('The D4 snapshot requires a complete, validated HPC run.')
        self.question = settings['d4_question']
        self.model = status['model']
        evaluation = json.loads((folder / 'comparison.json').read_bytes())
        if evaluation['review_provenance']['model'] != self.model or evaluation['review_provenance']['job'] != status['job']:
            raise ValueError('The displayed evaluation does not match the D4 archive.')
        methods = ('clean_review', 'sic3', 'tfidf', 'sic3_review', 'tfidf_review')
        self.evaluation = [{k: row[k] for k in ('metric', 'periods', 'expected', *methods)}
                           for row in evaluation['summary']]
        with tarfile.open(folder / 'frozen-retrieval-evidence.tar.gz', 'r:gz') as source:
            self.profiles = {g: json.load(source.extractfile(f'profiles/{g}.json')) for g in self.targets}
        if any(p['model'] != self.model or p['gvkey'] != g for g, p in self.profiles.items()):
            raise ValueError('D4 profiles do not match the reviewed run.')

    def result(self, target, engine):
        saved = json.loads((self.results / f'{target}.json').read_bytes())
        reviews = saved['all_20_reviews']
        raw = saved['unreviewed_top20']
        if (saved['review_error_count'] or saved['target']['gvkey'] != target
                or len({row['gvkey'] for row in raw}) != SHORTLIST
                or [r['candidate'] for r in reviews] != raw):
            raise ValueError('The archived D4 ranking and reviews do not agree.')

        def company(row):
            match = engine.company(row['gvkey'])
            if match['adsh'] != row['adsh'] or row['filed'] > AS_OF:
                raise ValueError('The app and D4 archive use different filing snapshots.')
            return match

        candidates = []
        for receipt in reviews:
            row, review = receipt['candidate'], receipt['review']
            if (receipt['target'] != target or receipt['model'] != self.model
                    or review['decision'] not in ('keep', 'reserve', 'exclude', 'uncertain')):
                raise ValueError('A D4 candidate is missing its original review.')
            candidates.append(dict(company(row), review_rank=row['rank'], semantic_score=row['score'],
                                   field_scores=row['field_scores'], review=review,
                                   evidence=receipt['candidate_evidence'],
                                   target_evidence=receipt['target_evidence']))
        fields = self.profiles[target]['fields']
        criteria = [f'{name} — {summary}' for name, summary in fields.items()]
        return dict(strategy=BENCHMARK, target=company(saved['target']), question_en=self.question,
                    question_original=self.question, criteria=criteria, candidates=candidates,
                    question_specification=dict(scope='company', criterion_mode='profile_overlap', criteria=criteria),
                    d4_profile=dict(fields=fields, selection_date=AS_OF, model=self.model),
                    review_k=SHORTLIST, policy=dict(review_limit=SHORTLIST, result_cap=SHORTLIST),
                    retrieval_source='Saved D4 snapshot · cleaned filing text and three-field semantic search',
                    review_note='All 20 candidates were reviewed. Full and partial matches are retained.',
                    stop_reason='shortlist_reviewed', full_rankings={BENCHMARK: [row['gvkey'] for row in raw]})
