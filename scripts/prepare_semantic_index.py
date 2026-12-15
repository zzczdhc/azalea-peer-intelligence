"""Build a Peer Finder Semantic index from one pre-parsed 10-K section corpus."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from baseline.text_similarity import TextArchive
from peer_lab.engine import REVISION, SECTIONS, digest
from peer_lab.semantic_chunks import ALGORITHM, BGEEncoder, segment


def build_index(manifest_path, source, output, section, encoder):
    """Publish a complete loader-compatible index in a new output directory."""
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    candidates = sorted(manifest['candidates'], key=lambda company: int(company['gvkey']))
    gvkeys = {int(company['gvkey']) for company in candidates}
    if not candidates or len(candidates) != len(gvkeys) or manifest.get('candidate_count', len(candidates)) != len(candidates):
        raise ValueError('Candidate manifest must contain its declared number of distinct GVKEYs.')
    if output.exists():
        raise FileExistsError(f'Choose a new output directory: {output}')

    output.parent.mkdir(parents=True, exist_ok=True)
    with TextArchive(source) as corpus, TemporaryDirectory(dir=output.parent) as scratch:
        entries = defaultdict(list)
        for name in corpus.namelist():
            if Path(name).suffix == '.txt':
                entries[Path(name).stem].append(name)
        index_dir = Path(scratch) / 'index'
        (index_dir / 'companies').mkdir(parents=True)
        rows = []
        for company in candidates:
            accession = company['adsh']
            matches = entries.get(accession, [])
            if not matches and section != 'business':
                continue
            preferred = company.get('archive_entry') if section == 'business' else None
            if preferred in matches:
                entry = preferred
            elif len(matches) == 1:
                entry = matches[0]
            else:
                problem = 'ambiguous' if matches else 'missing'
                raise ValueError(f'{section}: {problem} text for accession {accession}')
            raw = corpus.read(entry)
            source_hash = hashlib.sha256(raw).hexdigest()
            if section == 'business' and source_hash != company['source_sha256']:
                raise ValueError(f'Business source hash mismatch for accession {accession}')
            segmentation, vectors = segment(raw.decode('utf-8-sig'), encoder)
            gvkey = int(company['gvkey'])
            metadata = index_dir / 'companies' / f'{gvkey}.json'
            vector_file = metadata.with_suffix('.npy')
            metadata.write_text(json.dumps({'segmentation': segmentation, 'source_sha256': source_hash},
                                           ensure_ascii=False) + '\n', encoding='utf-8')
            np.save(vector_file, vectors, allow_pickle=False)
            rows.append(dict(gvkey=gvkey, source_sha256=source_hash, chunks=len(vectors),
                             metadata_path=metadata.relative_to(index_dir).as_posix(),
                             vectors_path=vector_file.relative_to(index_dir).as_posix(),
                             metadata_sha256=digest(metadata), vectors_sha256=digest(vector_file)))
        if not rows:
            raise ValueError(f'{section}: no source filings matched the candidate manifest.')
        index = dict(complete=True, model_revision=REVISION, semantic_algorithm=ALGORITHM, section=section,
                     model_files=encoder.file_hashes, query_independent=True,
                     candidate_manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
                     company_count=len(rows), chunk_count=sum(row['chunks'] for row in rows), companies=rows)
        (index_dir / 'index_manifest.json').write_text(json.dumps(index, indent=2) + '\n', encoding='utf-8')
        if output.exists():
            raise FileExistsError(f'Choose a new output directory: {output}')
        index_dir.rename(output)
    return index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True, help='Prepared candidate_manifest.json')
    parser.add_argument('--section', choices=SECTIONS, required=True)
    parser.add_argument('--source', type=Path, required=True, help='Directory or ZIP of accession-named section texts')
    parser.add_argument('--model-dir', type=Path, required=True, help='Directory containing the local BGE encoder and tokenizer')
    parser.add_argument('--output', type=Path, required=True, help='New directory for this section index')
    args = parser.parse_args()
    try:
        result = build_index(args.manifest, args.source, args.output, args.section, BGEEncoder(args.model_dir))
    except (ValueError, OSError) as error:
        parser.exit(1, f'{error}\n')
    print(f"Indexed {result['company_count']} issuers and {result['chunk_count']} chunks in {args.output}.")


if __name__ == '__main__':
    main()
