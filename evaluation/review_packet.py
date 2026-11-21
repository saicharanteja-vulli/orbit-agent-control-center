"""Export Orbit generation results for human review. Reads saved JSON; needs no model.

Usage: python3 evaluation/review_packet.py report.json --strategy hybrid > review.json
Have the reviewer fill verdict and notes for each claim or abstention. Suggested
verdicts: supported, partly_supported, unsupported, justified_abstention,
unjustified_abstention, and provider_error. Keep the original report for provenance.
"""
import argparse
import hashlib
import json
from pathlib import Path


def packet(report, strategy):
    if not report.get('generation'):
        raise ValueError('use a generation report with recorded answers')
    reviews = []
    for row in report['rows']:
        if row['strategy'] != strategy:
            continue
        result = row.get('result') or {}
        passages = [
            {key: hit[key] for key in ('source_id', 'document_id', 'title', 'text')}
            for hit in result.get('retrieval', {}).get('hits', [])
        ]
        items = [
            {'claim': claim['text'], 'citations': claim['citations'], 'verdict': None, 'notes': ''}
            for claim in result.get('claims', [])
        ]
        if not items:
            items.append({'reason': row.get('error') or result.get('reason') or 'no_claim',
                          'verdict': None, 'notes': ''})
        reviews.append({'id': row['id'], 'question': row['question'],
                        'passages': passages, 'items': items})
    if not reviews:
        raise ValueError(f'no rows for strategy {strategy!r}')
    return {'dataset': report['dataset_version'], 'reviews': reviews}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report', type=Path)
    parser.add_argument('--strategy', required=True)
    args = parser.parse_args()
    data = args.report.read_bytes()
    try:
        result = packet(json.loads(data), args.strategy)
    except (KeyError, ValueError) as exc:
        parser.error(str(exc))
    result['report_sha256'] = hashlib.sha256(data).hexdigest()
    print(json.dumps(result, indent=2, ensure_ascii=False))
