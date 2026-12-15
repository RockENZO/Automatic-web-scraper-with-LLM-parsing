import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scrape import ScrapeResult
from structured_content import extract_blocks
from structured_parse import extract_structured
from verify_export import check_export, load_export


HTML = '<article>Ada €10</article>\r\n<article>Ada €10</article>'
URL = 'https://example.test/'


def response():
    records = []
    for block in ('b0001', 'b0002'):
        records.append({'values': {'name': 'Ada', 'price': '€10'},
                        'evidence': {key: {'block_id': block, 'quote': 'Ada €10'}
                                     for key in ('name', 'price')}})
    return json.dumps({'records': records})


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.capture = ScrapeResult('success', URL, URL, HTML)
        blocks = extract_blocks(HTML)
        fields = ['name', 'price']
        with patch('structured_parse.OllamaClient.invoke', return_value=response()):
            result = extract_structured([blocks], 'products', fields)
        self.doc = load_export(json.dumps({
            **result.as_dict(), 'source_url': URL, 'fields': fields,
            'capture': self.capture.as_dict(), 'source_blocks': {b.id: b.text for b in blocks}
        }).encode())

    def test_snapshot_and_blocks(self):
        with self.assertRaisesRegex(ValueError, 'snapshot_hash_mismatch'):
            check_export(self.doc, HTML.replace('\r', '').encode())
        self.doc['source_blocks']['b0002'] = 'Ada €20'
        with self.assertRaisesRegex(ValueError, 'source_blocks_mismatch'):
            check_export(self.doc, HTML.encode())

    def test_alternate_evidence(self):
        price = self.doc['records'][0]['evidence_sets'][1]['price']
        price['block_id'] = 'b0001'
        with self.assertRaisesRegex(ValueError, 'cross_record_evidence:1:2'):
            check_export(self.doc, HTML.encode())
        price['quote'] = '€20'
        with self.assertRaisesRegex(ValueError, 'unsupported_value_or_quote:1:2'):
            check_export(self.doc, HTML.encode())

    def test_missing_or_changed_primary(self):
        record = self.doc['records'][0]
        for replacement in ([], [record['evidence_sets'][1]]):
            record['evidence_sets'] = replacement
            with self.assertRaisesRegex(ValueError, 'primary_evidence_mismatch'):
                check_export(self.doc, HTML.encode())

    def test_cli_partial_and_bad_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            records = Path(directory) / 'partial_records.json'
            html = Path(directory) / 'page.html'

            def run(code):
                command = [sys.executable, str(Path(__file__).resolve().parents[1] / 'verify_export.py'),
                           str(records), str(html)]
                proc = subprocess.run(command, capture_output=True, text=True, timeout=15)
                self.assertEqual(proc.returncode, code, proc.stderr)
                self.assertNotIn('Ada', proc.stdout)
                return json.loads(proc.stdout)

            self.assertFalse(run(2)['consistent'])
            self.doc['status'] = 'partial'
            html.write_bytes(HTML.encode())
            records.write_text(json.dumps(self.doc))
            self.assertEqual(run(0), {'consistent': True, 'extraction_status': 'partial',
                                      'records': 1, 'blocks': 2, 'evidence_sets': 2})
            for invalid in ('{"Ada":1,"Ada":2}', 'NaN', '[]', '{}'):
                records.write_text(invalid)
                self.assertFalse(run(1)['consistent'])

    def test_streamlit_export_round_trip(self):
        from streamlit.testing.v1 import AppTest
        app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / 'main.py'), default_timeout=20)
        app.session_state['page_html'] = HTML
        app.session_state['original_url'] = URL
        app.session_state['capture_document'] = self.capture.as_dict()
        app.run()
        app.text_area[0].set_value('products')
        app.text_input[1].set_value('name,price')
        with patch('structured_parse.OllamaClient.invoke', return_value=response()):
            app.button[1].click().run()
        self.assertFalse(app.exception)
        doc = app.session_state['extraction_document']
        self.assertEqual(check_export(doc, HTML.encode())['evidence_sets'], 2)
