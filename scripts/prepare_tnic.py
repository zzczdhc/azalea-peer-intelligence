"""Build optional, cohort-filtered TNIC Top30 nominations from the original ZIP."""
import argparse
import hashlib
import heapq
import io
import json
import math
from pathlib import Path
import zipfile


def sha256(path):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def prepare(archive, manifest, output):
    companies = {int(c['gvkey']) for c in json.loads(manifest.read_text())['candidates']}
    heaps = {g: [] for g in companies}
    seen = set()
    with zipfile.ZipFile(archive) as source, source.open('tnic3_data.txt') as raw:
        stream = io.TextIOWrapper(raw)
        if stream.readline().split() != ['year', 'gvkey1', 'gvkey2', 'score']:
            raise ValueError('Unexpected TNIC header')
        for line in stream:
            year, left, right, score = line.rstrip('\r\n').split('\t')
            if year != '2023':
                continue
            g, peer = int(left), int(right)
            if g not in companies or peer not in companies or g == peer or score.strip() in ('', '.'):
                continue
            value = float(score)
            if not math.isfinite(value):
                raise ValueError('Non-finite TNIC score')
            if (g, peer) in seen:
                raise ValueError('Duplicate eligible TNIC pair')
            seen.add((g, peer))
            hit = (value, -peer)
            if len(heaps[g]) < 30:
                heapq.heappush(heaps[g], hit)
            elif hit > heaps[g][0]:
                heapq.heapreplace(heaps[g], hit)
    data = {'version': 'tnic-top30-v1', 'year': 2023, 'top_k': 30,
            'candidate_manifest_sha256': sha256(manifest), 'source_archive_sha256': sha256(archive),
            'peers': {str(g): [{'gvkey': -peer, 'score': value} for value, peer in sorted(heaps[g], reverse=True)]
                      for g in sorted(companies)}}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(data, separators=(',', ':')) + '\n')
    return data


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = prepare(args.archive, args.manifest, args.output)
    print(f'Prepared TNIC 2023 Top30 for {len(result["peers"])} issuers; missing coverage is kept empty.')
