"""Export existing frozen ranks for the demo; no labels, training or inference."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from peer_lab.intent_ranking import VERSION, select_intent_order


def export(root, output):
    manifest = json.loads((root / 'score_manifest.json').read_text())
    cases = json.loads((root / 'iteration9/candidate_universe.json').read_text())['cases']
    intents = {case['case_id']: case['intent'] for case in cases}
    paths = ['score_manifest.json', 'iteration9/candidate_universe.json',
             'iteration29/scores.npz', 'iteration30/scores.npz', 'iteration45/scores.npz']
    with np.load(root / paths[2], allow_pickle=False) as prior, \
            np.load(root / paths[3], allow_pickle=False) as frozen, \
            np.load(root / paths[4], allow_pickle=False) as extra:
        gvkeys = frozen['gvkeys']
        if not np.array_equal(gvkeys, prior['gvkeys']) or not np.array_equal(gvkeys, extra['gvkeys']):
            raise ValueError('Frozen ranker universes differ.')
        exported = []
        for qi, question in enumerate(manifest['questions']):
            intent = intents[question['case_id']]
            order = select_intent_order(intent, prior['orders'][0, qi], prior['prior_orders'][qi])
            if not np.array_equal(order, frozen['orders'][0, qi]):
                raise ValueError('Intent selection does not reproduce the frozen primary ranking.')
            exported.append({'case_id': question['case_id'], 'target': question['target_gvkey'],
                'question': question['question_en'], 'intent': intent,
                'order': [int(gvkeys[i]) for i in order],
                'supplement_order': [int(gvkeys[i]) for i in extra['orders'][2, qi, :60]]})
    data = {'version': VERSION, 'candidate_count': manifest['candidate_count'],
        'index_hashes': manifest['index_hashes'], 'cases': exported,
        'provenance': {'primary': 'iteration30 explicit intent selection over frozen iteration29/28',
            'supplement': 'iteration45 experimental supplement; not a promoted primary ranker',
            'source_sha256': {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in paths}}}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')) + '\n')
    print(json.dumps({'output': str(output), 'cases_verified': len(exported),
                      'labels_exported': False, 'inference_calls': 0}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--research-root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    export(args.research_root, args.output)
