from array import array
from functools import partial
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from baseline.dense import dense_neighbours, dense_status
from baseline.overlap import overlap_result
from baseline.serve import Handler


class DenseImport(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.corpus = self.root / 'dense-business-2023'
        self.corpus.mkdir()
        config = dict(section='business', model='fixture-model', revision='fixture-revision', records=4)
        self.audit = dict(completed=True, documents=4, dimensions=3, run_id='fixture-run', config=config)
        (self.corpus / 'audit.json').write_text(json.dumps(self.audit))
        (self.corpus / 'config.json').write_text(json.dumps(config))
        self.path = self.corpus / 'business_dense.sqlite'
        with sqlite3.connect(self.path) as db:
            db.execute('CREATE TABLE vectors(year INTEGER,gvkey INTEGER,adsh TEXT,filed TEXT,vector BLOB,run_id TEXT)')
            for gvkey, vector in [(1, (1, 0, 0)), (2, (1, 0, 0)), (3, (0, 1, 0)), (4, (-1, 0, 0))]:
                db.execute('INSERT INTO vectors VALUES(2023,?,?,?,?,?)',
                           (gvkey, '0000000001-23-000001', '2023-02-03', array('f', vector).tobytes(), 'fixture-run'))
        self.db = sqlite3.connect(self.root / 'tnic.sqlite')
        self.addCleanup(self.db.close)
        self.db.executescript('CREATE TABLE identities(gvkey INTEGER,name TEXT,ticker TEXT);'
                              'CREATE TABLE firms(year INTEGER,gvkey INTEGER);'
                              'CREATE TABLE peers(year INTEGER,gvkey INTEGER,peer INTEGER,rank INTEGER);')
        self.db.executemany('INSERT INTO identities VALUES(?,?,?)', [(i, 'Company ' + str(i), 'X' + str(i)) for i in range(1, 5)])
        self.db.execute('INSERT INTO firms VALUES(2023,1)')
        self.db.execute('INSERT INTO peers VALUES(2023,1,2,1)')
        self.db.commit()
        for section, values in [('risk', [(2, (0, 1, 0)), (3, (1, 0, 0))]),
                                ('mda', [(2, (-1, 0, 0)), (4, (1, 0, 0))])]:
            folder = self.root / ('dense-'+section+'-2023')
            shutil.copytree(self.corpus, folder)
            config = dict(self.audit['config'], section=section)
            audit = dict(self.audit, config=config, run_id=section+'-run')
            (folder / 'config.json').write_text(json.dumps(config))
            (folder / 'audit.json').write_text(json.dumps(audit))
            path = folder / (section+'_dense.sqlite')
            (folder / 'business_dense.sqlite').rename(path)
            with sqlite3.connect(path) as db:
                db.execute('UPDATE vectors SET run_id=?', (section+'-run',))
                for gvkey, vector in values:
                    db.execute('UPDATE vectors SET vector=? WHERE gvkey=?', (array('f', vector).tobytes(), gvkey))

    def result(self, year=2023, gvkey=1):
        return dense_neighbours(self.root, self.db, year, gvkey)

    def test_full_corpus_cosine_self_exclusion_and_signed_scores(self):
        result = self.result()
        self.assertTrue(result['available'])
        self.assertEqual(result['total_candidates'], 3)
        self.assertEqual([p['gvkey'] for p in result['peers']], [2, 3, 4])
        self.assertEqual([p['score'] for p in result['peers']], [1, 0, -1])
        self.assertEqual(result['peers'][0]['name'], 'Company 2')
        self.assertTrue(result['peers'][0]['source_url'].endswith('0000000001-23-000001-index.htm'))

    def test_missing_company_or_year_is_unavailable_without_substitution(self):
        self.assertFalse(self.result(gvkey=99)['available'])
        self.assertFalse(self.result(year=2022)['available'])
        shutil.copytree(self.corpus, self.root / 'dense-business-2022')
        self.assertIn('year does not match', self.result(year=2022)['reason'])

    def test_sections_use_separate_corpora_and_rankings(self):
        for section, first, label in [('business', 2, 'Business'), ('risk', 3, 'Risk Factors'), ('mda', 4, 'MD&A')]:
            with self.subTest(section=section):
                result = dense_neighbours(self.root, self.db, 2023, 1, section=section)
                self.assertTrue(result['available'])
                self.assertEqual(result['peers'][0]['gvkey'], first)
                self.assertEqual(result['section_label'], label)
                self.assertEqual(result['section'], section)
                self.assertEqual(dense_status(self.root, 2023, section)['documents'], 4)

    def test_missing_section_focal_does_not_fall_back_to_business(self):
        with sqlite3.connect(self.root / 'dense-risk-2023/risk_dense.sqlite') as db:
            db.execute('UPDATE vectors SET gvkey=99 WHERE gvkey=1')
        self.assertTrue(self.result()['available'])
        result = dense_neighbours(self.root, self.db, 2023, 1, section='risk')
        self.assertFalse(result['available'])
        self.assertIn('Risk Factors', result['reason'])
        self.assertFalse(dense_status(self.root, 2022, 'mda')['available'])

    def test_mislabeled_section_is_rejected(self):
        folder = self.root / 'dense-risk-2023'
        audit = json.loads((folder / 'audit.json').read_text())
        audit['config']['section'] = 'mda'
        (folder / 'audit.json').write_text(json.dumps(audit))
        (folder / 'config.json').write_text(json.dumps(audit['config']))
        self.assertFalse(dense_status(self.root, 2023, 'risk')['available'])

    def test_partial_or_mismatched_run_is_not_served(self):
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE vectors SET run_id='different-run' WHERE gvkey=2")
        self.assertFalse(self.result()['available'])
        self.audit['completed'] = False
        (self.corpus / 'audit.json').write_text(json.dumps(self.audit))
        self.assertFalse(dense_status(self.root, 2023)['available'])

    def test_vector_corruption_is_rejected_and_cache_refreshes(self):
        self.assertEqual(self.result()['peers'][0]['score'], 1)
        with sqlite3.connect(self.path) as db:
            db.execute('UPDATE vectors SET vector=? WHERE gvkey=2', (array('f', (0, 1, 0)).tobytes(),))
        self.assertEqual(self.result()['peers'][0]['score'], 0)
        with sqlite3.connect(self.path) as db:
            db.execute('UPDATE vectors SET vector=? WHERE gvkey=2', (array('f', (float('nan'), 0, 0)).tobytes(),))
        self.assertFalse(self.result()['available'])

    def test_embedding_overlap_uses_actual_top_peers_and_missing_stays_unavailable(self):
        result = overlap_result(self.db, 2023, 1, 3, ['tnic', 'dense'], dense_result=self.result())
        self.assertEqual(result['intersection_count'], 1)
        self.assertEqual(result['union_count'], 3)
        self.assertEqual(sum(r['count'] for r in result['regions']), 3)
        self.assertFalse(overlap_result(self.db, 2023, 1, 3, ['tnic', 'dense'])['available'])

    def test_http_routes_serve_dense_data_and_distinguish_missing_year(self):
        class QuietHandler(Handler):
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(QuietHandler, data=self.root))
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
        thread.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}'
            with urllib.request.urlopen(base + '/api/dense?year=2023&gvkey=1') as response:
                self.assertEqual(json.load(response)['peers'][0]['gvkey'], 2)
            with urllib.request.urlopen(base + '/api/dense/status?year=2022') as response:
                self.assertFalse(json.load(response)['available'])
            for section, first in [('risk', 3), ('mda', 4)]:
                with urllib.request.urlopen(base + '/api/dense?year=2023&gvkey=1&section='+section) as response:
                    result = json.load(response)
                    self.assertEqual(result['peers'][0]['gvkey'], first)
                    self.assertEqual(result['section'], section)
            with urllib.request.urlopen(base + '/api/overlap?year=2023&gvkey=1&methods=tnic,dense&dense_section=mda') as response:
                self.assertEqual(json.load(response)['sets'][1]['label'], 'MD&A embedding')
            with urllib.request.urlopen(base + '/api/overlap?year=2023&gvkey=1&methods=dense_business,dense_risk,dense_mda') as response:
                comparison = json.load(response)
                self.assertEqual([s['label'] for s in comparison['sets']], ['Business embedding','Risk Factors embedding','MD&A embedding'])
                self.assertEqual(len(comparison['regions']), 7)
            with self.assertRaises(urllib.error.HTTPError) as section_error:
                urllib.request.urlopen(base + '/api/dense?year=2023&section=invalid')
            self.assertEqual(section_error.exception.code, 400)
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(base + '/api/dense?year=invalid')
            self.assertEqual(error.exception.code, 400)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
