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


def _comparison_index(document):
    """Index validated records by their exact field values, independent of row order."""
    total = document.get('total_chunks')
    completed = document.get('completed_chunks')
    if (document['status'] != 'success' or type(total) is not int or total < 1
            or type(completed) is not int or completed != total
            or document.get('failed_chunks') != [] or document.get('rejected_records') != []):
        raise EvidenceError('requires_complete_export')
    fields = sorted(document['fields'])
    index = {}
    for row, record in enumerate(document['records'], 1):
        key = tuple(record['values'][field] for field in fields)
        if key in index:
            raise EvidenceError(f'duplicate_record:{row}')
        # Keep each multi-field citation together. Flattening loses co-occurrence.
        citations = [json.dumps(item, sort_keys=True) for item in record['evidence_sets']]
        distinct = set(citations)
        if len(distinct) != len(citations):
            raise EvidenceError(f'duplicate_evidence:{row}')
        index[key] = (row, citations[0], distinct)
    return index


def compare_exports(candidate_bytes, baseline_bytes, html):
    """Verify both downloads before reporting changes by one-based row number."""
    candidate = load_export(candidate_bytes)
    result = check_export(candidate, html)
    current = _comparison_index(candidate)
    try:
        baseline = load_export(baseline_bytes)
        check_export(baseline, html)
        previous = _comparison_index(baseline)
    except EvidenceError as error:
        raise EvidenceError(f'baseline:{error}') from error
    if candidate['source_url'] != baseline['source_url']:
        raise EvidenceError('different_source')
    if set(candidate['fields']) != set(baseline['fields']):
        raise EvidenceError('different_fields')
    description = candidate.get('description')
    if not isinstance(description, str) or not description.strip() or description != baseline.get('description'):
        raise EvidenceError('different_or_missing_description')

    added = [row for key, (row, _, _) in current.items() if key not in previous]
    removed = [row for key, (row, _, _) in previous.items() if key not in current]
    changed = []
    for key, (row, primary, evidence) in current.items():
        if key not in previous:
            continue
        old_row, old_primary, old_evidence = previous[key]
        if primary != old_primary or evidence != old_evidence:
            changed.append({
                'baseline_row': old_row, 'candidate_row': row,
                'primary_changed': primary != old_primary,
                'sets_added': len(evidence - old_evidence),
                'sets_removed': len(old_evidence - evidence),
            })
    result['comparison'] = {
        'baseline_sha256': sha256(baseline_bytes).hexdigest(),
        'candidate_sha256': sha256(candidate_bytes).hexdigest(),
        'html_sha256': sha256(html).hexdigest(),
        'added_candidate_rows': added, 'removed_baseline_rows': removed,
        'changed_citations': changed, 'unchanged_records': len(current) - len(added) - len(changed),
        'changed': bool(added or removed or changed),
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('records', type=Path)
    parser.add_argument('html', type=Path)
    parser.add_argument('--baseline', type=Path, help='Compare two complete exports of the same snapshot')
    parser.add_argument('--fail-on-change', action='store_true', help='Exit 3 for verified differences')
    args = parser.parse_args()
    if args.fail_on_change and args.baseline is None:
        parser.error('--fail-on-change requires --baseline')
    try:
        data, html = args.records.read_bytes(), args.html.read_bytes()
        if args.baseline is None:
            result = check_export(load_export(data), html)
        else:
            result = compare_exports(data, args.baseline.read_bytes(), html)
    except EvidenceError as error:
        print(json.dumps({'consistent': False, 'error': str(error)}))
        return 1
    except (OSError, ValueError, RecursionError, OverflowError, AssertionError):
        print(json.dumps({'consistent': False, 'error': 'input_error'}))
        return 2
    print(json.dumps(result))
    return 3 if args.fail_on_change and result['comparison']['changed'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
