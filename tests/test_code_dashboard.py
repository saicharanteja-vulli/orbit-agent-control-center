import http.client
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from code_workflow.dashboard import make_handler

class DashboardBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(self.tmp.name))
        self.port = self.server.server_port
        self.server.RequestHandlerClass = make_handler(self.tmp.name, port=self.port)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.tmp.cleanup()

    def request(self, path, method='GET', body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port)
        conn.request(method, path, body, headers or {})
        response = conn.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        conn.close()
        return result

    def token(self):
        return json.loads(self.request('/api/bootstrap')[2])['token']

    def test_cross_origin_cannot_read_bootstrap(self):
        self.assertEqual(self.request('/api/bootstrap', headers={'Origin':'https://evil.example'})[0], 403)
        self.assertEqual(self.request('/api/bootstrap', headers={'Sec-Fetch-Site':'cross-site'})[0], 403)

    def test_rebinding_host_blocked(self):
        self.assertEqual(self.request('/api/bootstrap', headers={'Host':'evil.example'})[0], 403)

    def test_api_requires_session_token(self):
        self.assertEqual(self.request('/api/runs')[0], 403)
        self.assertEqual(self.request('/api/runs', headers={'X-Orbit-Code':self.token()})[0], 200)

    def test_malformed_and_oversized_requests_rejected(self):
        headers = {'X-Orbit-Code':self.token(), 'Content-Type':'application/json'}
        self.assertEqual(self.request('/api/runs', 'POST', '[]', headers)[0], 400)
        self.assertEqual(self.request('/api/runs', 'POST', '{}', {**headers,'Content-Length':'3000001'})[0], 400)
        self.assertEqual(self.request('/api/runs', 'POST', '{}', {**headers,'Content-Type':'text/plain'})[0], 415)

    def test_static_security_headers_and_no_traversal(self):
        status, headers, body = self.request('/')
        self.assertEqual(status, 200)
        self.assertIn(b'Code review', body)
        self.assertEqual(headers['X-Frame-Options'], 'DENY')
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(self.request('/../store.py', headers={'X-Orbit-Code':self.token()})[0],404)

if __name__ == '__main__':
    unittest.main()
