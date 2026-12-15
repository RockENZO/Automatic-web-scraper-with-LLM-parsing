"""Offline consistency check for a structured download and its saved HTML."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from structured_content import extract_blocks
from structured_parse import unique_object, validate_fields, validate_records


class EvidenceError(ValueError):
    """Safe diagnostic code with optional one-based record and citation indexes."""


def check_export(document, html):
    """Return counts only. Never print page content or follow paths in the export."""
    if not isinstance(document, dict) or not isinstance(document.get('capture'), dict):
        raise EvidenceError('missing_capture')
    capture = document['capture']
    if (capture.get('status') != 'success' or not isinstance(document.get('source_url'), str)
            or not document['source_url'] or document['source_url'] != capture.get('final_url')):
        raise EvidenceError('capture_mismatch')
    if sha256(html).hexdigest() != capture.get('html_sha256'):
        raise EvidenceError('snapshot_hash_mismatch')
    text = html.decode('utf-8')
    if len(text) != capture.get('html_characters'):
        raise EvidenceError('snapshot_length_mismatch')
    blocks = {block.id: block.text for block in extract_blocks(text)}
    if not blocks or blocks != document.get('source_blocks'):
        raise EvidenceError('source_blocks_mismatch')
    sources = {key: [value] for key, value in blocks.items()}
    fields = document.get('fields')
    if not isinstance(fields, list) or not all(isinstance(f, str) for f in fields):
        raise EvidenceError('invalid_fields')
    try:
        validate_fields(fields)
    except ValueError as error:
        raise EvidenceError('invalid_fields') from error
    records = document.get('records')
    if not isinstance(records, list) or not records or document.get('status') not in ('success', 'partial'):
        raise EvidenceError('invalid_records')
    count = 0
    for row, record in enumerate(records, 1):
        if not isinstance(record, dict) or set(record) != {'values', 'evidence', 'evidence_sets'}:
            raise EvidenceError(f'invalid_record:{row}')
        citations = record['evidence_sets']
        if not isinstance(citations, list) or not citations or citations[0] != record['evidence']:
            raise EvidenceError(f'primary_evidence_mismatch:{row}')
        for position, evidence in enumerate(citations, 1):
            candidate = {'values': record['values'], 'evidence': evidence}
            try:
                _, rejected = validate_records([candidate], sources, fields)
            except ValueError as error:
                raise EvidenceError(f'invalid_evidence:{row}:{position}') from error
            if rejected:
                raise EvidenceError(f"{rejected[0]['reason']}:{row}:{position}")
            count += 1
    return {'consistent': True, 'extraction_status': document['status'],
            'records': len(records), 'evidence_sets': count, 'blocks': len(blocks)}


def load_export(data):
    def reject_constant(_):
        raise EvidenceError('invalid_number')

    try:
        return json.loads(data.decode('utf-8'), object_pairs_hook=unique_object,
                          parse_constant=reject_constant)
    except ValueError as error:
        raise EvidenceError('invalid_json') from error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('records', type=Path)
    parser.add_argument('html', type=Path)
    args = parser.parse_args()
    try:
        result = check_export(load_export(args.records.read_bytes()), args.html.read_bytes())
    except EvidenceError as error:
        print(json.dumps({'consistent': False, 'error': str(error)}))
        return 1
    except (OSError, ValueError, RecursionError, OverflowError, AssertionError):
        print(json.dumps({'consistent': False, 'error': 'input_error'}))
        return 2
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
