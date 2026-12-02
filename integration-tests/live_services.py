"""Real HTTP/Docker integration in an isolated CI fixture; no GitHub publication."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.request

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from code_workflow.services import Services
from code_workflow.source import content_hash
from code_workflow.store import Store
from code_workflow.workflow import Workflow


class LocalOnly(Services):
    def request(self, service, *args, **kwargs):
        if service in {'github', 'model'}:
            raise AssertionError('Integration fixture must not contact GitHub or claim model generation')
        return super().request(service, *args, **kwargs)


def wait_ready(url, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                return json.load(response)
        except Exception:
            time.sleep(.25)
    raise RuntimeError('Service did not become ready: ' + url)


def main():
    root = Path(__file__).resolve().parents[1]
    proof = Path(os.environ['PROOF_CHECKOUT']).resolve()
    relay = Path(os.environ['RELAY_CHECKOUT']).resolve()
    processes = []
    report = {'scope': 'Real local HTTP services and Docker; imported fixture patch; automated test-owner approval; no GitHub writes', 'checks': []}
    with tempfile.TemporaryDirectory() as temp:
        temp = Path(temp)
        env = {**os.environ, 'PROOF_DATA': str(temp / 'proof'), 'RELAY_DATA': str(temp / 'relay'), 'PYTHONPATH': str(root)}
        log = (temp / 'services.log').open('w')
        try:
            for checkout, module, port in [(proof, 'proof.app:app', 8100), (relay, 'relay.app:app', 8080)]:
                processes.append(subprocess.Popen([sys.executable, '-m', 'uvicorn', module, '--host', '127.0.0.1', '--port', str(port)], cwd=checkout, env=env, stdout=log, stderr=log))
            processes.append(subprocess.Popen([sys.executable, '-m', 'relay.worker'], cwd=relay, env=env, stdout=log, stderr=log))
            assert wait_ready('http://127.0.0.1:8100/api/runtime')['ready'], 'Proof Docker runtime unavailable'
            wait_ready('http://127.0.0.1:8080/api/status')
            with httpx.Client(base_url='http://127.0.0.1:8080', trust_env=False, headers={'X-Relay-Client': 'dashboard'}) as owner:
                response = owner.post('/api/setup', json={'username': 'fixture_owner', 'password': secrets.token_urlsafe(24)})
                response.raise_for_status()
                owner.headers['X-Relay-CSRF'] = response.json()['csrf']
                response = owner.post('/api/agents', json={'name': 'CI fixture coordinator', 'tools': ['save_file']})
                response.raise_for_status()
                os.environ['RELAY_API_KEY'] = response.json()['key']
                original = (root / 'examples/code-workflow/app.py').read_text()
                replacement = original.replace('price - percent', 'price * (100 - percent) / 100')
                spec = json.loads((root / 'examples/code-workflow/spec.json').read_text())
                store = Store(temp / 'controller')
                flow = Workflow(store, LocalOnly())
                rid = flow.create([{'path': 'app.py', 'content': original}], spec['issue'], spec['checks'],
                                  {'repository': 'fixture/not-published', 'base_ref': 'main', 'base_sha': 'a' * 40})
                flow.generate(rid, proposal={'rationale': 'Correct the percentage calculation.', 'changes': [{'path': 'app.py', 'before_sha256': content_hash(original), 'content': replacement}]})
                flow.verify(rid, store.get(rid)['proof_digest'])
                deadline = time.monotonic() + 180
                while time.monotonic() < deadline:
                    state = flow.poll_proof(rid)
                    if state not in {'queued', 'running'}:
                        break
                    time.sleep(.5)
                assert store.get(rid)['state'] == 'verified', store.get(rid).get('verification')
                report['checks'].append('Baseline failure improved and regression contracts passed in real Docker containers')
                flow.request_approval(rid)
                try:
                    flow.approval(store.get(rid))
                    raise AssertionError('Pending approval was accepted')
                except ValueError:
                    pass
                report['checks'].append('Pending real Relay action blocks publication')
                aid = store.get(rid)['relay_id']
                action = owner.get('/api/actions/' + aid)
                action.raise_for_status()
                decision = owner.post('/api/actions/' + aid + '/decision', json={'approved': True, 'digest': action.json()['digest'], 'note': 'Automated fixture owner decision in isolated CI; not a real user approval'})
                decision.raise_for_status()
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    state = owner.get('/api/actions/' + aid).json()['status']
                    if state == 'succeeded':
                        break
                    time.sleep(.25)
                flow.approval(store.get(rid))
                report['checks'].append('Real Relay worker artifact matches exact approved publication packet')
                store.db.close()
                store = Store(temp / 'controller')
                assert store.get(rid)['state'] == 'awaiting_approval'
                report['checks'].append('Coordinator state survives reopening')
                report['verification'] = store.get(rid)['verification']
                store.db.close()
                report['status'] = 'passed'
        finally:
            for process in processes:
                process.terminate()
            for process in processes:
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            log.close()
            os.environ.pop('RELAY_API_KEY', None)
    Path('live-integration-result.json').write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
