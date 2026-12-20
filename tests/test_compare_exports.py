"""Offline regression tests. All predictions are hand-written fixtures."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scrape import ScrapeResult
from structured_content import extract_blocks
from verify_export import compare_exports, EvidenceError

ROOT = Path(__file__).resolve().parents[1]
HTML = b'<article>Ada $10</article><article>Ada $10</article><article>Bob $20</article>'


def record(name, price, *blocks):
    citations = [{'name': {'block_id': block, 'quote': name},
                  'price': {'block_id': block, 'quote': price} if price else None}
                 for block in blocks]
    return {'values': {'name': name, 'price': price},
            'evidence': citations[0], 'evidence_sets': citations}


def export(rows, html=HTML, url='https://example.test/'):
    text = html.decode()
    return {'source_url': url, 'capture': ScrapeResult('success', url, url, text).as_dict(),
            'source_blocks': {b.id: b.text for b in extract_blocks(text)},
            'fields': ['name', 'price'], 'description': 'List items', 'records': rows,
            'status': 'success', 'total_chunks': 1, 'completed_chunks': 1,
            'failed_chunks': [], 'rejected_records': []}


def encode(doc):
    return json.dumps(doc).encode()


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.old = export([record('Ada', '$10', 'b0001', 'b0002'), record('Bob', '$20', 'b0003')])
        self.new = deepcopy(self.old)

    def compare(self):
        return compare_exports(encode(self.new), encode(self.old), HTML)['comparison']

    def test_order_and_metadata_do_not_change_content(self):
        self.new['fields'].reverse()
        self.new['records'].reverse()
        self.new['elapsed_seconds'] = 42
        self.new['records'][0]['values'] = dict(price='$20', name='Bob')
        diff = self.compare()
        self.assertFalse(diff['changed'])
        self.assertEqual(diff['unchanged_records'], 2)
        for key, data in [('baseline', encode(self.old)), ('candidate', encode(self.new)), ('html', HTML)]:
            self.assertEqual(diff[key + '_sha256'], sha256(data).hexdigest())

    def test_values_and_evidence_are_distinct(self):
        self.new['records'] = [record('Bob', None, 'b0003'), record('Ada', '$10', 'b0002', 'b0001')]
        diff = self.compare()
        self.assertEqual(diff['removed_baseline_rows'], [2])
        self.assertEqual(diff['added_candidate_rows'], [1])
        self.assertEqual(diff['unchanged_records'], 0)
        self.assertEqual(diff['changed_citations'], [
            dict(baseline_row=1, candidate_row=2, primary_changed=True, sets_added=0, sets_removed=0)])
        self.new['records'][1] = record('Ada', '$10', 'b0001')
        self.assertEqual(self.compare()['changed_citations'], [
            dict(baseline_row=1, candidate_row=2, primary_changed=False, sets_added=0, sets_removed=1)])

    def test_requires_comparable_inputs(self):
        other = 'https://different.test/'
        for update, reason in [
            ({'status': 'partial'}, 'requires_complete_export'),
            ({'total_chunks': True}, 'requires_complete_export'),
            ({'completed_chunks': 0}, 'requires_complete_export'),
            ({'failed_chunks': [1]}, 'requires_complete_export'),
            ({'rejected_records': [{}]}, 'requires_complete_export'),
            ({'records': self.old['records'] * 2}, 'duplicate_record'),
            ({'records': [record('Ada', '$10', 'b0001', 'b0001')]}, 'duplicate_evidence'),
            ({'description': 'Other'}, 'different_or_missing_description'),
            ({'source_url': other, 'capture': dict(self.old['capture'], final_url=other)}, 'different_source'),
        ]:
            with self.subTest(reason=reason):
                self.new = {**self.old, **update}
                with self.assertRaisesRegex(EvidenceError, reason):
                    self.compare()

    def test_schema_change_even_when_both_exports_validate(self):
        self.new['fields'] = ['name']
        for row in self.new['records']:
            del row['values']['price']
            for citation in row['evidence_sets']:
                del citation['price']
        with self.assertRaisesRegex(EvidenceError, 'different_fields'):
            self.compare()

    def test_validates_both_sides_first(self):
        self.old['records'][0]['evidence_sets'][1]['price']['quote'] = 'invalid'
        with self.assertRaisesRegex(EvidenceError, 'baseline:unsupported_value_or_quote:1:2'):
            self.compare()
        self.new['capture']['html_sha256'] = 'invalid'
        with self.assertRaisesRegex(EvidenceError, '^snapshot_hash_mismatch'):
            self.compare()

    def test_public_snapshot_cli(self):
        html = (ROOT / 'evaluation/public_snapshots/20261008/book_attic.html').read_bytes()
        url = 'https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html'
        with tempfile.TemporaryDirectory() as folder:
            page, old, new = [Path(folder) / name for name in ('page.html', 'old.json', 'new.json')]
            page.write_bytes(html)
            old.write_bytes(encode(export([record('A Light in the Attic', '£51.77', 'b0001')], html, url)))
            new.write_bytes(encode(export([record('A Light in the Attic', None, 'b0001')], html, url)))
            cmd = [sys.executable, str(ROOT / 'verify_export.py'), str(new), str(page), '--baseline', str(old)]
            for extra, code in [([], 0), (['--fail-on-change'], 3), (['--fail-on-change'], 0)]:
                proc = subprocess.run(cmd + extra, text=True, capture_output=True, timeout=15)
                self.assertEqual(proc.returncode, code, proc.stderr)
                self.assertNotIn('Attic', proc.stdout + proc.stderr)
                self.assertNotIn('51.77', proc.stdout + proc.stderr)
                self.assertEqual(json.loads(proc.stdout)['comparison']['changed'], new.read_bytes() != old.read_bytes())
                if code == 3:
                    new.write_bytes(old.read_bytes())
