"""Loopback-only single-owner review desk. Credentials stay in server environment."""
import json
import mimetypes
from pathlib import Path
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from .services import Services
from .source import canonical
from .store import Store
from .workflow import Workflow


def make_handler(directory, services_factory=Services, port=8130):
    token = secrets.token_urlsafe(32)
    slots = threading.BoundedSemaphore(2)
    static = Path(__file__).parent / 'static'
    origin = 'http://127.0.0.1:' + str(port)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Do not write issue text or source to access logs.

        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def send(self, status, data, mime='application/json'):
            body = canonical(data).encode() if mime == 'application/json' else data
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)

        def boundary(self):
            if self.headers.get('Host') != '127.0.0.1:' + str(port):
                self.send(403, {'error': 'Open this desk at ' + origin})
                return False
            if self.headers.get('Origin') not in {None, origin} or self.headers.get('Sec-Fetch-Site') == 'cross-site':
                self.send(403, {'error': 'Cross-origin request blocked'})
                return False
            return True

        def authorized(self):
            if not secrets.compare_digest(self.headers.get('X-Orbit-Code', ''), token):
                self.send(403, {'error': 'Refresh the review desk to reconnect'})
                return False
            return True

        def do_GET(self):
            if not self.boundary():
                return
            path = urlsplit(self.path).path
            if path == '/api/bootstrap':
                return self.send(200, {'token': token})
            assets = {'/': ('index.html', 'text/html; charset=utf-8'), '/app.js': ('app.js', 'text/javascript; charset=utf-8'), '/style.css': ('style.css', 'text/css; charset=utf-8')}
            if path in assets:
                name, mime = assets[path]
                return self.send(200, (static / name).read_bytes(), mime)
            if not self.authorized():
                return
            store = Store(directory)
            try:
                if path == '/api/runs':
                    rows = store.db.execute('SELECT id,state,payload FROM runs ORDER BY rowid DESC LIMIT 100').fetchall()
                    return self.send(200, [{'id': r['id'], 'state': r['state'], 'issue': json.loads(r['payload'])['issue']} for r in rows])
                match = re.fullmatch(r'/api/runs/([a-f0-9]{32})', path)
                if match:
                    run = store.get(match[1])
                    return self.send(200, {**run, 'events': store.history(match[1])})
                self.send(404, {'error': 'Not found'})
            except ValueError as exc:
                self.send(400, {'error': str(exc)})
            finally:
                store.db.close()

        def do_POST(self):
            if not self.boundary() or not self.authorized():
                return
            if self.headers.get('Content-Type') != 'application/json' or self.headers.get('Transfer-Encoding'):
                return self.send(415, {'error': 'Use bounded JSON requests'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 3000000:
                    raise ValueError('Request must be between 1 byte and 3 MB')
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError('JSON object required')
            except (ValueError, TimeoutError):
                return self.send(400, {'error': 'Invalid or oversized JSON request'})
            if not slots.acquire(blocking=False):
                return self.send(429, {'error': 'Two operations are already active; wait for them to finish'})
            store = None
            try:
                store = Store(directory)
                flow = Workflow(store, services_factory())
                path = urlsplit(self.path).path
                if path == '/api/runs':
                    rid = flow.create(body['files'], body['issue'], body['checks'], body['target'], body.get('entrypoint', 'app:app'))
                    return self.send(201, {'id': rid})
                match = re.fullmatch(r'/api/runs/([a-f0-9]{32})/(generate|verify|poll|approve|publish|resume-relay|reconcile-proof)', path)
                if not match:
                    return self.send(404, {'error': 'Not found'})
                rid, action = match.groups()
                if action == 'generate':
                    model = body.get('model', 'qwen3:1.7b')
                    if not isinstance(model, str) or not re.fullmatch(r'[A-Za-z0-9_.:/-]{1,120}', model):
                        raise ValueError('Invalid model name')
                    flow.generate(rid, model=model)
                elif action == 'verify':
                    flow.verify(rid, body['confirmed_digest'])
                elif action == 'poll':
                    flow.poll_proof(rid)
                elif action == 'approve':
                    flow.request_approval(rid)
                elif action == 'publish':
                    flow.publish(rid)
                elif action == 'resume-relay':
                    flow._submit_relay(rid)
                elif action == 'reconcile-proof':
                    flow.reconcile_proof(rid, body['proof_id'])
                self.send(200, {'id': rid, 'state': store.get(rid)['state']})
            except (ValueError, KeyError, TypeError, SyntaxError) as exc:
                self.send(400, {'error': str(exc)[:300]})
            except Exception:
                self.send(503, {'error': 'Operation could not be confirmed. Inspect the saved run state before retrying. Check that the required local service is running.'})
            finally:
                if store is not None:
                    store.db.close()
                slots.release()

    return Handler


def serve(directory):
    server = ThreadingHTTPServer(('127.0.0.1', 8130), make_handler(directory))
    server.daemon_threads = False
    print('Orbit code review desk: http://127.0.0.1:8130', flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
