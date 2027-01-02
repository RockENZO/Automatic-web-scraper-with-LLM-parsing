import io
import json
import unittest
import urllib.error
import config
from pathlib import Path
from unittest.mock import Mock, patch
from structured_content import Block, extract_blocks, chunk_blocks
from structured_parse import extract_structured, validate_response, validate_fields


class StructuredTests(unittest.TestCase):
    def check_citation(self, value, quote, text):
        response = json.dumps({'records': [{'values': {'price': value},
                                            'evidence': {'price': {'block_id': 'b0001', 'quote': quote}}}]})
        accepted, rejected = validate_response(response, [Block('b0001', text)], ['price'])
        return 'accepted' if accepted else rejected[0]['reason']

    def test_value_cut_from_a_longer_number_is_rejected(self):
        for value, text in [('19.99', 'Price: $119.99'), ('5', '15 reviews'), ('299', '$1,299'),
                            ('19', '$19.99'), ('19.9', '$19.99'), ('299,50', '€1.299,50'),
                            ('12', '€12,50'), ('$1', '$1,299'), ('2026', '20261008')]:
            with self.subTest(value=value, text=text):
                # Cut inside the quote, and cut by the quote itself.
                self.assertEqual(self.check_citation(value, text, text), 'partial_number')
                self.assertEqual(self.check_citation(value, value, text), 'partial_number')

    def test_whole_numbers_and_parts_of_dates_or_codes_are_accepted(self):
        for value, text in [('19.99', 'Was $119.99, now $19.99.'), ('5', '15 sold, 5 left'),
                            ('2026', '2026-10-14'), ('2026', '14.10.2026'), ('20', '10,20,30'),
                            ('4.5', 'v4.5.1'), ('12', 'AB-12'), ('3', '3kg'), ('B5', 'Hall B5'),
                            ('5550 0101', '+61 8 5550 0101'), ('38', '青瓷杯¥38')]:
            with self.subTest(value=value, text=text):
                self.assertEqual(self.check_citation(value, text, text), 'accepted')
                self.assertEqual(self.check_citation(value, value, text), 'accepted')

    def test_recorded_model_responses_keep_every_accepted_record(self):
        root = Path(__file__).resolve().parents[1] / 'evaluation'
        accepted = 0
        for line in (root / 'reports/raw_responses_20260930.jsonl').read_text(encoding='utf-8').splitlines():
            run = json.loads(line)
            if run['variant'] != 'structured':
                continue
            case = json.loads((root / 'fixtures' / f"{run['case']}.json").read_text(encoding='utf-8'))
            chunks = chunk_blocks(extract_blocks(case['html']), 1400)
            for trace, chunk in zip(run['traces'], chunks):
                try:
                    records, rejected = validate_response(trace['response'], chunk, case['fields'])
                except ValueError:
                    continue  # a recorded response that never matched the schema
                accepted += len(records)
                self.assertNotIn('partial_number', [item['reason'] for item in rejected])
        self.assertEqual(accepted, 20)

    def test_deeply_nested_page_does_not_exhaust_python_stack(self):
        html = '<div>' * 1500 + '<article><p>Ada</p></article>' + '</div>' * 1500
        self.assertEqual([b.text for b in extract_blocks(html)], ['Ada'])

    def test_iterative_walk_keeps_record_and_loose_text_order(self):
        html = '<div>before<article>one</article>between<div><article>two</article></div>after</div>'
        self.assertEqual([b.text for b in extract_blocks(html)], ['before', 'one', 'between', 'two', 'after'])

    def test_table_headers_short_values_and_visible_contacts(self):
        html = '<body><header><address>a@b.test</address></header><div hidden>secret</div><table><tr><th>name</th><th>quantity</th></tr><tr><td>A</td><td>1</td></tr></table></body>'
        blocks = extract_blocks(html)
        self.assertEqual([b.text for b in blocks], ['a@b.test', 'name: A\nquantity: 1'])

    def test_repeated_header_rows_are_not_extraction_records(self):
        html='<table><tr><th>Name</th><th>Price</th></tr><tr><td>Ada</td><td>10</td></tr><tr><th>Name</th><th>Price</th></tr><tr><td>Bob</td><td>20</td></tr></table>'
        self.assertEqual([b.text for b in extract_blocks(html)],
                         ['Name: Ada\nPrice: 10','Name: Bob\nPrice: 20'])

    def test_new_column_header_applies_to_following_records(self):
        html='<table><tr><th>Name</th><th>Price</th></tr><tr><td>Ada</td><td>10</td></tr><tr><th>Name</th><th>Quantity</th></tr><tr><td>Bob</td><td>2</td></tr></table>'
        self.assertEqual([b.text for b in extract_blocks(html)],
                         ['Name: Ada\nPrice: 10','Name: Bob\nQuantity: 2'])

    def test_explicit_row_header_cells_remain_data(self):
        html='<table><tr><th>Name</th><th>Price</th></tr><tr><th scope="row">Ada</th><th scope="row">10</th></tr></table>'
        self.assertEqual([b.text for b in extract_blocks(html)],['Name: Ada\nPrice: 10'])

    def test_spanning_group_header_preserves_columns(self):
        html='<table><tr><th>Name</th><th>Price</th></tr><tr><th colspan="2">Featured</th></tr><tr><td>Ada</td><td>10</td></tr></table>'
        self.assertEqual([b.text for b in extract_blocks(html)],['Name: Ada\nPrice: 10'])

    def test_uppercase_row_scope_remains_data(self):
        html='<table><tr><th>Name</th><th>Price</th></tr><tr><th scope="ROW">Ada</th><th scope="ROW">10</th></tr></table>'
        self.assertEqual([b.text for b in extract_blocks(html)],['Name: Ada\nPrice: 10'])

    def test_nested_headers_do_not_replace_outer_columns(self):
        html='<table><tr><th>Name</th><th>Details</th></tr><tr><td>Ada</td><td><table><tr><th>Key</th><th>Value</th></tr><tr><td>x</td><td>1</td></tr></table></td></tr><tr><td>Bob</td><td>plain</td></tr></table>'
        blocks=[b.text for b in extract_blocks(html)]
        self.assertEqual(blocks[-1],'Name: Bob\nDetails: plain')
        self.assertEqual(len(blocks),2)

    def test_table_cells_keep_inline_text_and_explicit_boundaries(self):
        html = (
            '<table><tr><th>Part<strong>No</strong></th><th>Price</th><th>Notes</th></tr>'
            '<tr><td><span>AB</span>-<b>12</b></td>'
            '<td>$<span>19</span><sup>.95</sup></td>'
            '<td><div>Blue <em>finish</em></div><div>In<br>stock</div></td></tr></table>'
        )
        self.assertEqual([block.text for block in extract_blocks(html)],
                         ['PartNo: AB-12\nPrice: $19.95\nNotes: Blue finish In stock'])

    def test_inline_markup_does_not_split_record_values(self):
        html = ('<article><h2>Ada <b>Lovelace</b></h2>'
                '<p>Price: <span class="amount">$10</span> each<br>Stock: 2</p></article>')
        blocks = extract_blocks(html)
        self.assertEqual([b.text for b in blocks],
                         ['Ada Lovelace\nPrice: $10 each\nStock: 2'])
        record = {'values': {'name': 'Ada Lovelace', 'price': '$10'}, 'evidence': {
            'name': {'block_id': blocks[0].id, 'quote': 'Ada Lovelace'},
            'price': {'block_id': blocks[0].id, 'quote': 'Price: $10'}}}
        self.assertEqual(validate_response(json.dumps({'records': [record]}), blocks,
                                           ['name', 'price']), ([record], []))

    def test_inline_markup_in_generic_container_stays_one_block(self):
        html = ('<div class="card"><span>Ada</span> <b>Lovelace</b> &middot; '
                'Price: <span class="amount">$10</span><br>Stock: <b>2</b>'
                '<div>Ships in <em>3</em> days</div>after <i>block</i></div>')
        blocks = extract_blocks(html)
        self.assertEqual([b.text for b in blocks],
                         ['Ada Lovelace · Price: $10', 'Stock: 2',
                          'Ships in 3 days', 'after block'])
        record = {'values': {'name': 'Ada Lovelace', 'price': '$10'}, 'evidence': {
            'name': {'block_id': blocks[0].id, 'quote': 'Ada Lovelace'},
            'price': {'block_id': blocks[0].id, 'quote': 'Price: $10'}}}
        self.assertEqual(validate_response(json.dumps({'records': [record]}), blocks,
                                           ['name', 'price']), ([record], []))

    def test_inline_wrapper_around_records_still_splits_them(self):
        html = ('<div><span>Intro <b>text</b></span>'
                '<span><article>one</article><article>two</article></span>'
                '<a href="#">tail</a></div>')
        self.assertEqual([b.text for b in extract_blocks(html)],
                         ['Intro text', 'one', 'two', 'tail'])

    def test_records_stay_whole_and_oversized_windows_overlap(self):
        blocks = [Block('a','A'*80),Block('b','B'*80)]
        chunks = chunk_blocks(blocks,180,20)
        self.assertEqual(len(chunks),2)
        text = 'one two three four '*40
        chunks = chunk_blocks([Block('long',text)],180,20)
        self.assertTrue(all(sum(len(b.text)+len(b.id)+12 for b in c)<=180 for c in chunks))
        self.assertTrue(all(c[0].id=='long' for c in chunks))
        self.assertEqual(chunks[0][0].text[-20:],chunks[1][0].text[:20])

    def test_preformatted_padding_does_not_block_structured_extraction(self):
        blocks = extract_blocks('<pre>name: Ada' + ' ' * 300 + 'name: Bob</pre>')
        chunks = chunk_blocks(blocks, max_length=100, overlap=20)
        self.assertEqual(len(chunks), 2)
        self.assertTrue(all(len(chunk) == 1 and chunk[0].id == blocks[0].id
                            for chunk in chunks))
        self.assertTrue(all(sum(len(b.text) + len(b.id) + 12 for b in chunk) <= 100
                            for chunk in chunks))
        model = Mock()
        model.invoke.side_effect = [
            json.dumps({'records': [{'values': {'name': name}, 'evidence': {
                'name': {'block_id': blocks[0].id, 'quote': 'name: ' + name}
            }}]}) for name in ('Ada', 'Bob')
        ]

        result = extract_structured(
            chunks, 'Extract names', ['name'], model_factory=lambda _: model
        )

        self.assertEqual(result.status, 'success')
        self.assertEqual([record['values']['name'] for record in result.records],
                         ['Ada', 'Bob'])
        self.assertEqual(model.invoke.call_count, 2)

    def record(self,value='Ada'):
        return {'values':{'name':value},'evidence':{'name':{'block_id':'b1','quote':'name: '+value}}}

    def test_unsupported_value_or_foreign_block_rejected(self):
        source = [Block('b1','name: Ada')]
        good,bad = validate_response(json.dumps({'records':[self.record('Ada'),self.record('Fake')]}),source,['name'])
        self.assertEqual(len(good),1)
        self.assertEqual(len(bad),1)
        item=self.record();item['evidence']['name']['block_id']='other'
        self.assertEqual(len(validate_response(json.dumps({'records':[item]}),source,['name'])[1]),1)

    def test_invalid_json_retries_and_uses_fallback(self):
        primary,fallback=Mock(),Mock()
        primary.invoke.return_value='not json'
        fallback.invoke.return_value=json.dumps({'records':[self.record()]})
        with patch('config.OLLAMA_MODEL','primary'),patch('config.OLLAMA_FALLBACK_MODEL','fallback'):
            result=extract_structured([[Block('b1','name: Ada')]],'name',['name'],model_factory=lambda name:primary if name=='primary' else fallback,sleep=lambda _:None)
        self.assertEqual(result.status,'success')
        self.assertEqual(result.models_used,['fallback'])

    def test_duplicate_records_are_merged_and_failure_visible(self):
        model=Mock();model.invoke.side_effect=[json.dumps({'records':[self.record(),self.record()]})]+[TimeoutError()]*4
        with patch('config.OLLAMA_MODEL','primary'),patch('config.OLLAMA_FALLBACK_MODEL','fallback'):
            result=extract_structured([[Block('b1','name: Ada')],[Block('b2','name: Bob')]],'name',['name'],model_factory=lambda _:model,sleep=lambda _:None)
        self.assertEqual((result.status,len(result.records),result.duplicate_records,result.failed_chunks),('partial',1,1,[2]))

    def test_duplicate_json_keys_are_rejected_at_every_depth(self):
        for response in [
            '{"records":[{}],"records":[]}',
            '{"records":[{"values":{"name":"Bob","name":"Ada"},"evidence":{"name":{"block_id":"b1","quote":"name: Ada"}}}]}',
            '{"records":[{"values":{"name":"Ada"},"evidence":{"name":{"block_id":"wrong","block_id":"b1","quote":"name: Ada"}}}]}',
        ]:
            with self.subTest(response=response), self.assertRaisesRegex(ValueError,'Duplicate'):
                validate_response(response,[Block('b1','name: Ada')],['name'])

    def test_duplicate_keys_retry_instead_of_false_empty_success(self):
        model=Mock()
        model.invoke.side_effect=['{"records":[{}],"records":[]}',json.dumps({'records':[self.record()]})]
        result=extract_structured([[Block('b1','name: Ada')]],'name',['name'],model_factory=lambda _:model,sleep=lambda _:None)
        self.assertEqual(result.status,'success')
        self.assertEqual(len(result.records),1)
        self.assertEqual(model.invoke.call_count,2)

    def test_schema_and_empty_response(self):
        for fields in [[],['name','name'],['bad-field']]:
            with self.assertRaises(ValueError):validate_fields(fields)
        model=Mock();model.invoke.return_value='{"records": []}'
        self.assertEqual(extract_structured([[Block('b1','nothing')]],'contacts',['name'],model_factory=lambda _:model).status,'empty')
        with self.assertRaises(ValueError):validate_response('{"records":[{"wrong":1}]}',[Block('b1','x')],['name'])

    def test_missing_primary_model_is_skipped_after_first_404(self):
        primary,fallback,sleep=Mock(),Mock(),Mock()
        primary.invoke.side_effect=urllib.error.HTTPError('http://localhost:11434/api/generate',404,'Not Found',{},io.BytesIO(b''))
        fallback.invoke.return_value='{"records": []}'
        chunks=[[Block('b%d'%i,'text')] for i in range(3)]
        result=extract_structured(chunks,'contacts',['name'],sleep=sleep,
                                  model_factory=lambda name:primary if name==config.OLLAMA_MODEL else fallback)
        self.assertEqual((result.status,result.completed_chunks,result.models_used),('empty',3,[config.OLLAMA_FALLBACK_MODEL]))
        self.assertEqual((primary.invoke.call_count,fallback.invoke.call_count),(1,3))
        sleep.assert_not_called()

if __name__=='__main__':unittest.main()
