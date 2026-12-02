"""Issue → candidate → Proof → Relay → draft PR, with explicit operator gates."""
import base64
import json
import re
import time
from urllib.parse import quote
from .source import canonical, content_hash, digest, retrieve, validate_snapshot, apply_proposal
from .services import model_request


def checks_normalized(checks):
    if not isinstance(checks, list) or not 1 <= len(checks) <= 12:
        raise ValueError('Supply 1–12 independently reviewed HTTP checks')
    result = []
    names = set()
    for c in checks:
        if not isinstance(c, dict) or set(c) - {'name', 'method', 'path', 'headers', 'body', 'expected_status', 'expected_json'}:
            raise ValueError('Invalid check fields')
        c = {'method': 'GET', 'headers': {}, 'body': None, 'expected_json': None, **c}
        if not isinstance(c.get('name'), str) or not 1 <= len(c['name']) <= 100 or c['name'] in names:
            raise ValueError('Check names must be unique and bounded')
        names.add(c['name'])
        path = c.get('path', '')
        if not isinstance(path, str) or not path.startswith('/') or path.startswith('//') or len(path) > 500 or '#' in path or any(ord(x) < 32 for x in path):
            raise ValueError('Check path must be local')
        if c['method'] not in {'GET', 'POST', 'PUT', 'PATCH', 'DELETE'} or type(c.get('expected_status')) is not int or not 100 <= c['expected_status'] <= 599:
            raise ValueError('Invalid method or expected status')
        if not isinstance(c['headers'], dict) or len(c['headers']) > 12:
            raise ValueError('Invalid headers')
        for k, v in c['headers'].items():
            if not re.fullmatch(r'[A-Za-z0-9-]{1,60}', k) or k.lower() in {'host', 'content-length', 'transfer-encoding', 'connection', 'authorization', 'cookie'}:
                raise ValueError('Unsafe or credential header')
            if not isinstance(v, str) or len(v) > 1000 or any(ord(x) < 32 or ord(x) > 126 for x in v):
                raise ValueError('Invalid header value')
        if c['body'] is not None and not isinstance(c['body'], (dict, list)):
            raise ValueError('Body must be a JSON object or array')
        if c['expected_json'] is not None and not isinstance(c['expected_json'], dict):
            raise ValueError('Expected JSON must be an object')
        if len(json.dumps(c).encode()) > 12000:
            raise ValueError('Check exceeds 12 KB')
        result.append(c)
    return result


class Workflow:
    def __init__(self, store, services):
        self.store, self.services = store, services

    def create(self, files, issue, checks, target, entrypoint='app:app'):
        files = validate_snapshot(files)
        if not isinstance(issue, str) or not 10 <= len(issue) <= 2000:
            raise ValueError('Issue must contain 10–2000 characters')
        if set(target) != {'repository', 'base_ref', 'base_sha'} or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', target['repository']):
            raise ValueError('Provide a repository, base_ref and base_sha')
        if not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_/-]{0,99}', target['base_ref']) or '..' in target['base_ref'] or '//' in target['base_ref'] or target['base_ref'].endswith('/'):
            raise ValueError('Unsupported base branch name')
        if not re.fullmatch(r'[a-f0-9]{40}', target['base_sha']):
            raise ValueError('Pin a full base commit SHA')
        if not re.fullmatch(r'[A-Za-z_]\w*(\.[A-Za-z_]\w*)*:[A-Za-z_]\w*', entrypoint):
            raise ValueError('Invalid Python entrypoint')
        module = entrypoint.split(':')[0].replace('.', '/')
        if not any(f['path'] in {module + '.py', module + '/__init__.py'} for f in files):
            raise ValueError('Include the entrypoint module')
        evidence = retrieve(files, issue)
        return self.store.create({'baseline': files, 'issue': issue, 'checks': checks_normalized(checks),
                                  'target': target, 'entrypoint': entrypoint, 'evidence': evidence})

    def generate(self, rid, model='qwen3:1.7b', proposal=None):
        run = self.store.get(rid)
        selected = {c['path'] for c in run['evidence']}
        files = [{**f, 'before_sha256': content_hash(f['content'])} for f in run['baseline'] if f['path'] in selected]
        request = model_request(run['issue'], run['evidence'], files, model)
        self.store.move(rid, 'ready', 'generating', note='One bounded proposal attempt; no source execution')
        started = time.monotonic()
        try:
            if proposal is None:
                response = self.services.request('model', 'POST', '/api/chat', request)
                if response.get('done') is not True:
                    raise ValueError('Incomplete model response')
                proposal = json.loads(response['message']['content'])
                usage = {k: response.get(k) for k in ['prompt_eval_count', 'eval_count']}
                mode = 'ollama'
            else:
                usage, mode = {}, 'imported-proposal'
            candidate, patch = apply_proposal(run['baseline'], proposal, selected)
            payload = {'github_import_id': None, 'title': 'Orbit code change ' + rid[:8], 'requirement': run['issue'],
                       'entrypoint': run['entrypoint'], 'baseline': run['baseline'], 'candidate': candidate,
                       'checks': run['checks'], 'execution_consent': True, 'proposal_id': None, 'tests_reviewed': True}
            self.store.move(rid, 'generating', 'candidate', {'candidate': candidate, 'patch': patch, 'proposal': proposal,
                            'proof_payload': payload, 'proof_digest': digest(payload),
                            'generation': {'mode': mode, 'model': model if mode == 'ollama' else None,
                                           'seconds': round(time.monotonic() - started, 3), **usage}}, 'Candidate syntax checked; behavior unverified')
        except Exception:
            self.store.move(rid, 'generating', 'generation_failed', note='Proposal failed validation or provider unavailable; no patch applied')
            raise

    def verify(self, rid, confirmed_digest):
        run = self.store.get(rid)
        if confirmed_digest != run['proof_digest']:
            raise ValueError('Review the exact source and checks, then confirm their digest')
        self.store.move(rid, 'candidate', 'proof_submitting', note='Operator consent to execute reviewed source in Proof recorded')
        try:
            reply = self.services.request('proof', 'POST', '/api/reviews', run['proof_payload'])
            if not re.fullmatch(r'[a-f0-9]{32}', reply.get('id', '')):
                raise ValueError('Invalid Proof receipt')
            self.store.move(rid, 'proof_submitting', 'verifying', {'proof_id': reply['id']})
        except Exception:
            self.store.move(rid, 'proof_submitting', 'proof_unknown', note='Submission may have succeeded; never automatically resubmit')
            raise

    def reconcile_proof(self, rid, proof_id):
        run = self.store.get(rid)
        if run['state'] not in {'proof_unknown', 'proof_submitting'} or not re.fullmatch(r'[a-f0-9]{32}', proof_id):
            raise ValueError('Only ambiguous Proof submissions can be reconciled')
        result = self.services.request('proof', 'GET', '/api/reviews/' + proof_id)
        if result.get('digest') != run['proof_digest']:
            raise ValueError('Proof input does not match this workflow')
        self.store.move(rid, run['state'], 'verifying', {'proof_id': proof_id}, 'Existing Proof receipt attached; nothing re-executed')

    def poll_proof(self, rid):
        run = self.store.get(rid)
        if run['state'] != 'verifying':
            raise ValueError('Run is not awaiting verification')
        result = self.services.request('proof', 'GET', '/api/reviews/' + run['proof_id'])
        if result.get('digest') != run['proof_digest']:
            raise ValueError('Proof input digest mismatch')
        if result['state'] in {'queued', 'running'}:
            return result['state']
        report = result.get('report', {})
        rows = report.get('rows', [])
        passed = (result['state'] == 'completed' and report.get('verdict') == 'checks_passed'
                  and report.get('input_digest') == run['proof_digest'] and len(rows) == len(run['checks'])
                  and all(row.get('candidate', {}).get('passed') is True for row in rows)
                  and [r.get('name') for r in rows] == [c['name'] for c in run['checks']])
        # A no-op suite is not sufficient: require at least one baseline failure fixed.
        improved = any(row.get('transition') == 'improved' for row in rows)
        state = 'verified' if passed and improved else 'blocked'
        evidence = {'id': run['proof_id'], 'input_digest': run['proof_digest'], 'verdict': report.get('verdict', 'inconclusive'),
                    'image': report.get('image'), 'checks': [{'name': r.get('name'), 'transition': r.get('transition'),
                    'baseline_passed': r.get('baseline', {}).get('passed'), 'candidate_passed': r.get('candidate', {}).get('passed')} for r in rows]}
        self.store.move(rid, 'verifying', state, {'verification': evidence}, 'Requires all candidate checks and a demonstrated baseline failure')
        return state

    def request_approval(self, rid):
        run = self.store.get(rid)
        if run['state'] != 'verified':
            raise ValueError('Only verified changes can request publication approval')
        pr_body = (run['issue'] + '\n\n' + run['proposal']['rationale'] + '\n\n'
                   'Proof input SHA-256: ' + run['proof_digest'] + '\nCandidate snapshot SHA-256: ' + digest(run['candidate']) + '\n\n'
                   'All supplied candidate HTTP contracts passed and at least one baseline failure improved. '
                   'This does not establish complete correctness. Human review required; no merge or deployment.\n\n'
                   'Workflow: ' + rid)
        packet = {'workflow': rid, 'action': 'create_draft_pull_request', 'target': run['target'],
                  'head_ref': 'orbit-code/' + rid, 'issue': run['issue'], 'patch': run['patch'],
                  'pr_title': 'Proposed fix: ' + run['issue'][:100], 'pr_body': pr_body,
                  'candidate_digest': digest(run['candidate']), 'verification': run['verification'],
                  'changes': run['proposal']['changes'], 'expires_at': int(time.time()) + 3600,
                  'notice': 'Approving this JSON artifact authorizes the coordinator to publish this exact patch as a draft PR. No merge or deployment. Tests cover only the supplied contracts.'}
        content = canonical(packet)
        if len(content) > 50000:
            raise ValueError('Approval packet exceeds Relay limit')
        request = {'title': 'Approve draft PR ' + rid[:8], 'reason': packet['notice'], 'tool': 'save_file',
                   'arguments': {'filename': 'code-review-' + rid + '.json', 'content': content},
                   'idempotency_key': 'orbit-code-' + rid, 'expires_in': 3600}
        if len(canonical(request).encode()) > 95000:
            raise ValueError('Encoded approval packet exceeds Relay transport budget')
        self.store.move(rid, 'verified', 'relay_submitting', {'approval_packet': packet, 'relay_request': request})
        self._submit_relay(rid)

    def _submit_relay(self, rid):
        run = self.store.get(rid)
        # Relay idempotency is explicit: identical requests may safely recover a lost response.
        if run['state'] not in {'relay_submitting', 'relay_unknown'}:
            raise ValueError('No pending Relay submission to resume')
        try:
            reply = self.services.request('relay', 'POST', '/v1/actions', run['relay_request'])
            if not re.fullmatch(r'[a-f0-9-]{36}', reply.get('id', '')):
                raise ValueError('Invalid Relay receipt')
            self.store.move(rid, run['state'], 'awaiting_approval', {'relay_id': reply['id']})
        except Exception:
            self.store.move(rid, run['state'], 'relay_unknown', note='Resume with the same sealed idempotency key')
            raise

    def approval(self, run):
        expected = run['relay_request']['arguments']
        status = self.services.request('relay', 'GET', '/v1/actions/' + run['relay_id'])
        if status.get('status') != 'succeeded':
            raise ValueError('Relay has not delivered an approved artifact: ' + str(status.get('status')))
        if status.get('tool') != 'save_file' or status.get('arguments') != expected or status.get('digest') != digest({'tool': 'save_file', 'arguments': expected}):
            raise ValueError('Relay approval payload mismatch')
        artifact = self.services.request('relay', 'GET', '/v1/actions/' + run['relay_id'] + '/artifact', raw=True)
        if artifact != expected['content'] or time.time() >= run['approval_packet']['expires_at']:
            raise ValueError('Approval is altered or expired')

    def publish(self, rid):
        run = self.store.get(rid)
        if run['state'] != 'awaiting_approval':
            raise ValueError('Publication already attempted or approval is unavailable')
        self.approval(run)
        target = run['target']
        prefix = '/repos/' + target['repository']
        live = self.services.request('github', 'GET', prefix + '/git/ref/heads/' + quote(target['base_ref'], safe='/'))
        if live['object']['sha'] != target['base_sha']:
            raise ValueError('Base branch moved; create and verify a new run')
        commit = self.services.request('github', 'GET', prefix + '/git/commits/' + target['base_sha'])
        tree_index = self.services.request('github', 'GET', prefix + '/git/trees/' + commit['tree']['sha'] + '?recursive=1')
        if tree_index.get('truncated') is not False:
            raise ValueError('Remote tree is incomplete')
        modes = {f['path']: f['mode'] for f in tree_index['tree'] if f['type'] == 'blob'}
        # Prove the reviewed local snapshot corresponds to this exact remote base.
        for f in run['baseline']:
            if modes.get(f['path']) not in {'100644', '100755'}:
                raise ValueError('Remote source is missing or not a regular file')
            remote = self.services.request('github', 'GET', prefix + '/contents/' + f['path'] + '?ref=' + target['base_sha'])
            if remote.get('type') != 'file' or remote.get('encoding') != 'base64' or base64.b64decode(remote['content']).decode() != f['content']:
                raise ValueError('Remote base source differs from reviewed snapshot')
        self.store.move(rid, 'awaiting_approval', 'publishing', note='Approval rechecked; publication attempt claimed exactly once')
        try:
            entries = [{'path': c['path'], 'mode': modes[c['path']], 'type': 'blob', 'content': c['content']} for c in run['proposal']['changes']]
            tree = self.services.request('github', 'POST', prefix + '/git/trees', {'base_tree': commit['tree']['sha'], 'tree': entries})
            self.store.move(rid, 'publishing', 'publishing', {'published_tree': tree['sha']}, 'Candidate tree created')
            created = self.services.request('github', 'POST', prefix + '/git/commits', {'message': 'Propose verified fix: ' + run['issue'][:100], 'tree': tree['sha'], 'parents': [target['base_sha']]})
            self.store.move(rid, 'publishing', 'publishing', {'published_commit': created['sha']}, 'Candidate commit created')
            # Check expiry/revocation and base drift again immediately before branch publication.
            self.approval(run)
            live = self.services.request('github', 'GET', prefix + '/git/ref/heads/' + quote(target['base_ref'], safe='/'))
            if live['object']['sha'] != target['base_sha']:
                raise ValueError('Base moved during publication; no branch created')
            branch = run['approval_packet']['head_ref']
            self.services.request('github', 'POST', prefix + '/git/refs', {'ref': 'refs/heads/' + branch, 'sha': created['sha']})
            self.store.move(rid, 'publishing', 'publishing', {'published_branch': branch}, 'New branch created; never updates an existing branch')
            packet = run['approval_packet']
            pr = self.services.request('github', 'POST', prefix + '/pulls', {'title': packet['pr_title'], 'head': branch, 'base': target['base_ref'], 'body': packet['pr_body'], 'draft': True})
            self.store.move(rid, 'publishing', 'published', {'pull_request': pr['html_url']}, 'Draft PR created')
        except Exception:
            self.store.move(rid, 'publishing', 'publish_unknown', note='Some GitHub writes may have succeeded. Inspect recorded IDs; do not replay publication')
            raise
