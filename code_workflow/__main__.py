import argparse
import json
import sys
from pathlib import Path
from .source import snapshot, canonical
from .store import Store
from .services import Services
from .workflow import Workflow


def read_json(path):
    p = Path(path)
    if p.stat().st_size > 2500000:
        raise ValueError('Input JSON exceeds 2.5 MB')
    return json.loads(p.read_text())


def main():
    parser = argparse.ArgumentParser(description='Orbit reviewed code workflow. Source never executes on the host.')
    parser.add_argument('--state-dir', default='.code-workflow', help='Dedicated private directory, not a shared project directory')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('serve', help='Open the local code-review dashboard on port 8130')
    init = sub.add_parser('init', help='Read an explicit source manifest and seal a run')
    init.add_argument('--root', required=True)
    init.add_argument('--spec', required=True, help='JSON: files, issue, checks, target, entrypoint')
    for command in ['show', 'generate', 'verify', 'poll', 'approve', 'resume-relay', 'publish', 'reconcile-proof']:
        p = sub.add_parser(command)
        p.add_argument('run')
        if command == 'show':
            p.add_argument('--full', action='store_true', help='Print source and exact verification payload for review')
        if command == 'generate':
            p.add_argument('--model', default='qwen3:1.7b')
            p.add_argument('--proposal', help='Import a proposal JSON; explicitly labeled as imported, not model-generated')
        if command == 'verify':
            p.add_argument('--confirm', required=True, help='Exact proof_digest after reviewing source and HTTP checks')
        if command == 'reconcile-proof':
            p.add_argument('--proof-id', required=True)
    args = parser.parse_args()
    if args.command == 'serve':
        from .dashboard import serve
        serve(args.state_dir)
        return
    store = Store(args.state_dir)
    flow = Workflow(store, Services())
    try:
        if args.command == 'init':
            spec = read_json(args.spec)
            rid = flow.create(snapshot(args.root, spec['files']), spec['issue'], spec['checks'], spec['target'], spec.get('entrypoint', 'app:app'))
            print(canonical({'run': rid, 'state': 'ready'}))
            return
        rid = args.run
        if args.command == 'generate':
            flow.generate(rid, args.model, read_json(args.proposal) if args.proposal else None)
        elif args.command == 'verify':
            flow.verify(rid, args.confirm)
        elif args.command == 'poll':
            flow.poll_proof(rid)
        elif args.command == 'approve':
            flow.request_approval(rid)
        elif args.command == 'resume-relay':
            flow._submit_relay(rid)
        elif args.command == 'publish':
            flow.publish(rid)
        elif args.command == 'reconcile-proof':
            flow.reconcile_proof(rid, args.proof_id)
        run = store.get(rid)
        if args.command == 'show' and args.full:
            print(json.dumps({**run, 'events': store.history(rid)}, indent=2))
        else:
            keep = ['id', 'state', 'issue', 'evidence', 'patch', 'proof_digest', 'proof_id', 'verification', 'generation', 'relay_id', 'pull_request']
            print(json.dumps({k: run[k] for k in keep if k in run}, indent=2))
    finally:
        store.db.close()


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # HTTP bodies can include credentials/source; do not dump them in CLI errors.
        print('Workflow stopped: ' + type(exc).__name__ + (': ' + str(exc) if isinstance(exc, ValueError) else '. Inspect saved state; do not blindly retry external writes.'), file=sys.stderr)
        sys.exit(1)
