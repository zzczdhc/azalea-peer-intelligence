"""Evaluate filing-date gross margin forecasts on the frozen EVAL10 cohort."""
import argparse
import json
from pathlib import Path
from statistics import mean

from peer_lab.chat_server import D4_QUESTION
from peer_lab.full_semantic import FullUniverseChatEngine
from peer_lab.gross_margin_forecast import gross_margin_forecast


def evaluate(workspace):
    directory = workspace / 'outputs/peer-chat/financials'
    engine = FullUniverseChatEngine(workspace, 'http://127.0.0.1:8892')
    profiles = {int(g): profile for g, profile in
                json.loads((directory/'profiles-v5.json').read_bytes())['profiles'].items()}
    presets = json.loads((Path(__file__).resolve().parents[1]/'examples/questions.json').read_bytes())
    rows = []
    for preset in presets:
        target = preset['target']

        def ranked():
            order, scores, *_ = engine.rank_companies(target, D4_QUESTION, lambda: False)
            return zip(order, scores)

        result = gross_margin_forecast(directory, target, profiles, engine.companies, ranked)
        result.update(ticker=preset['label'], target=target, input_accession=profiles[target]['adsh'],
                      input_filed=profiles[target]['filed'])
        if result['status'] == 'ready' and result['actual']:
            actual = result['actual']['value']
            result['absolute_errors'] = {'baseline': abs(result['base'] - actual)}
            for method in ('semantic', 'sic3'):
                if not result[method]['used_baseline']:
                    result['absolute_errors'][method] = abs(result[method]['value'] - actual)
        rows.append(result)

    methods = ('baseline', 'semantic', 'sic3')
    matched = [r['absolute_errors'] for r in rows if len(r.get('absolute_errors', {})) == len(methods)]
    return dict(question=D4_QUESTION, sample_count=len(rows), matched_count=len(matched),
                coverage={m: sum(m in r.get('absolute_errors', {}) for r in rows) for m in methods},
                mae={m: mean(r[m] for r in matched) for m in methods} if matched else {},
                manifest_sha256=engine.manifest_hash, rows=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = evaluate(args.workspace.resolve())
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + '\n')
    print(json.dumps({k: v for k, v in report.items() if k != 'rows'}, indent=2))


if __name__ == '__main__':
    main()
