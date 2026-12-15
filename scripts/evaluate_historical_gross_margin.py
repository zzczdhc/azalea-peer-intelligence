"""Encode exact historical filings and evaluate the fixed D4 forecast."""
import argparse
from collections import defaultdict, OrderedDict
from contextlib import ExitStack
from functools import cached_property
import json
from pathlib import Path
from statistics import mean
import sys
from types import SimpleNamespace
from zipfile import ZipFile

import numpy as np

from peer_lab.chat_server import D4_QUESTION
from peer_lab.engine import SECTIONS, digest
from peer_lab import gross_margin_forecast as forecast_module
from peer_lab.gross_margin_forecast import gross_margin_forecast
from peer_lab.server import write_json


class FilingVectors:
    def __init__(self, args, plan, sources):
        self.args = args
        self.plan = plan
        self.sources = sources
        initial = json.loads((args.workspace/'data/candidate_manifest.json').read_bytes())['candidates']
        names = {row['gvkey']:row['adsh'] for row in initial}
        needed = set().union(*(set(row['text_accessions']) for row in plan['cohorts']
                               if row['status'] == 'pending_vectors'))
        self.by_issuer = defaultdict(list)
        for accession in sorted(needed):
            self.by_issuer[plan['filings'][accession]['gvkey']].append(accession)
        self.unusable = set()
        self.existing = {}
        for section in SECTIONS:
            directory = args.workspace/'data/section_cache'/f'semantic-{section}'
            index = json.loads((directory/'index_manifest.json').read_bytes())
            self.existing[section] = {names[row['gvkey']]: directory/row['vectors_path']
                                      for row in index['companies']}

    @cached_property
    def chunker(self):
        sys.path.insert(0, str(self.args.chunker_dir))
        from build_full_semantic_cache import Encoder, segment

        class ReusingEncoder(Encoder):
            def __init__(self, options):
                super().__init__(options)
                self.memo = OrderedDict()

            def contents(self, batches):
                tokens = [tuple(ids) for ids in batches]
                absent = list(dict.fromkeys(ids for ids in tokens if ids not in self.memo))
                if absent:
                    values = super().contents([list(ids) for ids in absent])
                    self.memo.update(zip(absent, values))
                result = np.stack([self.memo[ids] for ids in tokens])
                for ids in dict.fromkeys(tokens):
                    self.memo.move_to_end(ids)
                while len(self.memo) > 120_000:
                    self.memo.popitem(last=False)
                return result

        options = SimpleNamespace(
            device=self.args.device, threads=4, batch_size=16,
            coreml_runtime=self.args.coreml_runtime,
            tokenizer=self.args.model_dir/'bge-tokenizer.json',
            onnx=self.args.model_dir/'bge-base-en-v1.5.onnx')
        return ReusingEncoder(options), segment

    def cache_path(self, section, accession):
        return self.args.cache/section/f'{accession}.npy'

    def needs_vectors(self, section, accession):
        return (accession not in self.existing[section] and (section, accession) not in self.unusable
                and not self.cache_path(section, accession).is_file())

    @cached_property
    def batch_segmenter(self):
        sys.path.insert(0, str(self.args.batch_chunker_dir))
        from semantic_encoder import segment_batch
        return segment_batch

    def prefetch(self, accessions):
        encoder, _ = self.chunker
        for section in SECTIONS:
            pending = {}
            for accession in accessions:
                if not self.needs_vectors(section, accession) or accession in pending:
                    continue
                text = self.filing_text(section, accession)
                if text is None:
                    continue
                pending[accession] = text
                issuer = self.plan['filings'][accession]['gvkey']
                for sibling in self.by_issuer[issuer]:
                    if sibling not in pending and self.needs_vectors(section, sibling):
                        text = self.filing_text(section, sibling)
                        if text is not None:
                            pending[sibling] = text
            if pending:
                results = self.batch_segmenter(list(pending.values()), encoder)
                for accession, (_, values) in zip(pending, results, strict=True):
                    self.save_vectors(section, accession, values)

    def vector(self, section, accession):
        if original := self.existing[section].get(accession):
            return np.load(original, allow_pickle=False)
        output = self.cache_path(section, accession)
        if output.is_file():
            return np.load(output, allow_pickle=False)
        if (section, accession) in self.unusable:
            return None
        values = self.encode_filing(section, accession)
        if values is None:
            return None
        # Encode adjacent annual filings while identical token windows are in the
        # encoder's memo. Each historical ranking still selects its own accession.
        issuer = self.plan['filings'][accession]['gvkey']
        for sibling in self.by_issuer[issuer]:
            if self.needs_vectors(section, sibling):
                self.encode_filing(section, sibling)
        return values

    def filing_text(self, section, accession):
        source = self.plan['sources'][section]
        name = source['entries'].get(accession)
        if name is None:
            self.unusable.add((section, accession))
            return None
        opened = self.sources[section]
        raw = opened.read(name) if isinstance(opened, ZipFile) else (opened/name).read_bytes()
        text = raw.decode('utf-8-sig', errors='replace')
        if len(text.strip()) < 500:
            self.unusable.add((section, accession))
            return None
        encoder, _ = self.chunker
        if not encoder.ids(text):
            self.unusable.add((section, accession))
            return None
        return text

    def encode_filing(self, section, accession):
        text = self.filing_text(section, accession)
        if text is None:
            return None
        encoder, segment = self.chunker
        _, values = segment(text, encoder)
        self.save_vectors(section, accession, values)
        return values

    def save_vectors(self, section, accession, values):
        if (values.dtype != np.float32 or values.ndim != 2 or not len(values)
                or values.shape[1] != 768 or not np.isfinite(values).all()):
            raise ValueError(f'Invalid vectors for {section} {accession}')
        output = self.cache_path(section, accession)
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_suffix('.partial')
        with temporary.open('wb') as out:
            np.save(out, values, allow_pickle=False)
        temporary.replace(output)


def score_filing(vectors, accession, query, anchors):
    best = []
    for section in SECTIONS:
        matrix = vectors.vector(section, accession)
        if matrix is None:
            continue
        cosines = matrix.astype(np.float64) @ np.column_stack((query, anchors[section]))
        scores = .7 * cosines[:, 0] + .3 * cosines[:, 1]
        if not np.isfinite(scores).all():
            raise ValueError(f'Invalid passage score for {section} {accession}')
        best.extend(sorted(scores, reverse=True)[:2])
    if not best:
        return None
    return float(np.mean(sorted(best, reverse=True)[:5]))


def collect_cases(args, plan, vectors):
    finance = args.financial_dir or args.workspace/'outputs/peer-chat/financials'
    signature = {'cohorts':digest(args.cohorts), 'forecast_code':digest(Path(forecast_module.__file__)),
                 'retrieval_code':digest(Path(__file__))}
    for path in (args.model_dir/'bge-tokenizer.json', args.model_dir/'bge-base-en-v1.5.onnx',
                 args.chunker_dir/'build_full_semantic_cache.py'):
        signature[path.name] = digest(path)
    if args.batch_chunker_dir:
        signature['semantic_encoder.py'] = digest(args.batch_chunker_dir/'semantic_encoder.py')
    for name in ('financial-trends.json','financial-trends-supplement.json'):
        if (path := finance/name).is_file():
            signature[name] = digest(path)
    resume = {}
    if args.output.is_file():
        checkpoint = json.loads(args.output.read_bytes())
        if checkpoint.get('question') == D4_QUESTION and checkpoint.get('inputs') == signature:
            resume = {r['accession']:r for r in checkpoint['rows'] if 'absolute_errors' in r}
    report = {'question':D4_QUESTION, 'inputs':signature, 'filing_archives':plan['archives'], 'rows':[]}
    filings = plan['filings']
    encoder, _ = vectors.chunker
    query = encoder.contents([encoder.ids(D4_QUESTION)])[0].astype(np.float64)
    query /= np.linalg.norm(query)
    cohorts = sorted(plan['cohorts'], key=lambda r: (r['unindexed_count'], r['cutoff']))
    for case in cohorts:
        if completed := resume.get(case['accession']):
            report['rows'].append(completed)
            continue
        if case['status'] != 'pending_vectors':
            report['rows'].append(case)
            continue
        target, target_accession = case['target'], case['accession']
        anchors = {}
        for section in SECTIONS:
            matrix = vectors.vector(section, target_accession)
            if matrix is not None:
                anchors[section] = matrix[np.argmax(matrix.astype(np.float64) @ query)].astype(np.float64)
            elif section == 'business':
                break
            else:
                anchors[section] = anchors['business']
        if len(anchors) != len(SECTIONS):
            report['rows'].append(dict(case, status='missing_target_text'))
            continue

        rows = {filings[a]['gvkey']: filings[a] for a in case['peer_accessions']}
        ranked = []
        accessions = case['text_accessions']
        for i, accession in enumerate(accessions, 1):
            if args.batch_chunker_dir and (i - 1) % 8 == 0:
                vectors.prefetch(accessions[i - 1:i + 7])
            if accession != target_accession:
                score = score_filing(vectors, accession, query, anchors)
                if score is not None:
                    ranked.append((filings[accession]['gvkey'], score))
            if i == 1 or i % 100 == 0:
                report['in_progress'] = {'ticker': case['ticker'], 'cutoff': case['cutoff'],
                                         'scored': i, 'candidate_count': len(case['text_accessions'])}
                write_json(args.output, report)
                print(report['in_progress'], flush=True)
        ranked.sort(key=lambda row: (-row[1], row[0]))
        forecast = gross_margin_forecast(finance, target, rows, rows, lambda: ranked)
        actual = forecast['actual']['value']
        errors = {'baseline': abs(forecast['base'] - actual)}
        for method in ('semantic', 'sic3'):
            if not forecast[method]['used_baseline']:
                errors[method] = abs(forecast[method]['value'] - actual)
        summary = {key: value for key, value in case.items()
                   if key not in ('peer_accessions', 'text_accessions')}
        report['rows'].append(summary | forecast | {'accession':target_accession,
                                                    'absolute_errors':errors,'scored':len(ranked)})
        print(case['ticker'], case['cutoff'], errors, flush=True)
        report.pop('in_progress', None)
        write_json(args.output, report)
    return report


def error_summary(rows):
    methods = ('baseline', 'semantic', 'sic3')
    matched = [row['absolute_errors'] for row in rows
               if all(m in row.get('absolute_errors', {}) for m in methods)]
    return dict(
        row_count=len(rows), matched_count=len(matched),
        coverage={m:sum(m in row.get('absolute_errors', {}) for row in rows) for m in methods},
        mae={m:mean(row[m] for row in matched) for m in methods} if matched else {},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('workspace', 'cohorts', 'chunker-dir', 'model-dir', 'cache', 'output'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--device', choices=['cpu','coreml','cuda'], default='coreml')
    parser.add_argument('--coreml-runtime', type=Path)
    parser.add_argument('--financial-dir', type=Path)
    parser.add_argument('--batch-chunker-dir', type=Path,
                        help='Reuse the validated batch segmenter from this directory.')
    args = parser.parse_args()
    plan = json.loads(args.cohorts.read_bytes())
    with ExitStack() as stack:
        paths = {section:Path(plan['sources'][section]['path']) for section in SECTIONS}
        sources = {section:(stack.enter_context(ZipFile(path)) if path.is_file() else path)
                   for section, path in paths.items()}
        report = collect_cases(args, plan, FilingVectors(args, plan, sources))
    rows = report['rows']
    report.update(error_summary(rows))
    years = sorted({r['cutoff'][:4] for r in rows})
    report['by_cutoff_year'] = {y:error_summary([r for r in rows if r['cutoff'].startswith(y)]) for y in years}
    report['complete_filing_window'] = error_summary([r for r in rows if not r['missing_filing_quarters']])
    write_json(args.output, report)


if __name__ == '__main__':
    main()
