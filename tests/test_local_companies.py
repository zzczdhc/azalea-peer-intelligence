import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from peer_lab.local_companies import attach_local_companies


class LocalCompanyTests(TestCase):
    def fixture(self, folder):
        engine = SimpleNamespace(eval_root=Path(folder), companies={1: {'cik': 10}}, manifest_hash='base',
            indices={'semantic': {s: SimpleNamespace(rows={}, chunk_count=0, hash=s)
                                  for s in ('business', 'risk', 'mda')}})
        metadata, vectors = Path(folder)/'chunks.json', Path(folder)/'vectors.npy'
        metadata.write_text('{"chunks":[]}')
        vectors.write_bytes(b'fixture')
        section = dict(gvkey=2, chunks=1, source_sha256='source',
            metadata_path=metadata.name, vectors_path=vectors.name,
            metadata_sha256=hashlib.sha256(metadata.read_bytes()).hexdigest(),
            vectors_sha256=hashlib.sha256(vectors.read_bytes()).hexdigest())
        company = dict(gvkey=2, cik=20, adsh='accession', source_sha256='source',
                       sections={'business': section})
        return engine, company

    def test_prepared_company_is_available_as_target_and_candidate(self):
        with TemporaryDirectory() as folder:
            engine, company = self.fixture(folder)
            (Path(folder)/'local_companies.json').write_text(json.dumps({'version':1,'companies':[company]}))
            attach_local_companies(engine, {'accession': ('New issuer', '7320')})
            self.assertEqual(engine.companies[2]['sic3'], '732')
            self.assertIn(2, engine.indices['semantic']['business'].rows)
            self.assertNotIn(2, engine.indices['semantic']['mda'].rows)
            self.assertNotEqual(engine.manifest_hash, 'base')

    def test_missing_data_does_not_partially_change_the_engine(self):
        with TemporaryDirectory() as folder:
            engine, company = self.fixture(folder)
            company['sections']['business']['vectors_path'] = 'absent.npy'
            (Path(folder)/'local_companies.json').write_text(json.dumps({'version':1,'companies':[company]}))
            with self.assertRaisesRegex(ValueError, 'Missing local business vectors'):
                attach_local_companies(engine, {'accession': ('New issuer', '7320')})
            self.assertEqual(set(engine.companies), {1})
            self.assertEqual(engine.manifest_hash, 'base')

    def test_duplicate_issuer_is_rejected(self):
        with TemporaryDirectory() as folder:
            engine, company = self.fixture(folder)
            company['cik'] = 10
            (Path(folder)/'local_companies.json').write_text(json.dumps({'version':1,'companies':[company]}))
            with self.assertRaisesRegex(ValueError, 'Duplicate local company'):
                attach_local_companies(engine, {'accession': ('New issuer', '7320')})
