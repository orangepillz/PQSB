"""Real loopback HTTP tests using public compromised fixtures, never a signer."""
from contextlib import ExitStack
import http.client
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer

from qsb2.coldcard import web
from qsb2.coldcard.store import Store

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FORBIDDEN = (
    'qsb2.legacy_four.Lock.__init__', 'qsb2.legacy_four.Lock.generate',
    'qsb2.p2wsh_pins.PinLock.__init__', 'qsb2.p2wsh_pins.PinLock.generate',
    'qsb2.p2wsh.Lock.__init__', 'qsb2.p2wsh.Lock.generate',
    'qsb2.solver.job', 'qsb2.solver.search', 'qsb2.solver.rate',
    'subprocess.Popen', 'subprocess.run',
)


class WatchHTTPTests(unittest.TestCase):
    def setUp(self):
        self.resources = ExitStack()
        self.addCleanup(self.resources.close)
        folder = self.resources.enter_context(tempfile.TemporaryDirectory())
        self.store = Store(Path(folder) / 'watch.sqlite')
        self.app = web.WatchApp(self.store, {}, token='public-test-token')
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), web.handler_for(self.app))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        self.port = self.server.server_address[1]
        self.guards = [self.resources.enter_context(patch(name, side_effect=AssertionError(name)))
                       for name in FORBIDDEN]
        self.fixture = next(b for b in json.loads((HERE / 'public-v1-vectors.json').read_text())
                            if b['network'] == 'regtest' and b['construction'] == 'segwit-pins')

    def stop(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()
        for guard in self.guards:
            guard.assert_not_called()

    def request(self, path, body=None, *, method=None, headers=None, raw=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        fields = {'Host': f'127.0.0.1:{self.port}', 'X-Token': self.app.token}
        fields.update(headers or {})
        encoded = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        try:
            connection.request(method or ('POST' if encoded is not None else 'GET'), path, encoded, fields)
            response = connection.getresponse()
            result = response.status, dict(response.getheaders()), response.read()
            return result
        finally:
            connection.close()

    def ok(self, path, body=None):
        status, _, raw = self.request(path, body)
        self.assertEqual(status, 200, raw)
        return json.loads(raw)

    def imported(self):
        return self.ok('/api/watch/import', {'batch': json.dumps(self.fixture), 'label': 'Public fixture'})

    def test_discovery_routes_are_bounded_public_and_quarantined(self):
        request=dict(network='regtest',account_start='0',account_count=1,start='0',count=4)
        plan=self.ok('/api/watch/discovery/plan',request)
        self.assertEqual(len(plan['requests']),26)
        self.assertEqual(self.request('/api/watch/discovery/plan',raw=b' '*4097)[0],400)
        self.assertEqual(self.request('/api/watch/discovery/import',raw=b'{}',
            headers={'Content-Length':str(4*1024*1024+1)})[0],400)
        batch=next(b for b in json.loads((HERE/'public-v2-vectors.json').read_text()) if b['network']=='regtest')
        detail=self.ok('/api/watch/discovery/import',dict(batch=json.dumps(batch),label='Recovery'))
        self.assertTrue(detail['discovery_only']);self.assertTrue(detail['allocation_disabled'])
        self.assertEqual(self.request('/api/watch/allocate',dict(wallet_id=detail['wallet_id'],role='receive',request_id='blocked'))[0],400)

    def test_import_list_detail_allocate_rename_backup_restore(self):
        wallet = self.imported()
        wid = wallet['wallet_id']
        self.assertEqual(self.ok('/api/watch/wallets')['wallets'][0]['wallet_id'], wid)
        self.assertEqual(self.ok('/api/watch/wallet', {'wallet_id': wid})['vaults'], wallet['vaults'])
        intent = dict(wallet_id=wid, role='receive', request_id='test-receive')
        first = self.ok('/api/watch/allocate', intent)
        self.assertEqual(self.ok('/api/watch/allocate', intent), first)
        self.assertTrue(first['address'].startswith('bcrt1'))
        renamed = self.ok('/api/watch/rename', {'wallet_id': wid, 'label': 'Renamed public fixture'})
        self.assertEqual(renamed['label'], 'Renamed public fixture')
        backup = self.ok('/api/watch/backup')
        self.assertEqual(backup['format'], 'coldcard-pqsb-watch-backup')
        restored = self.ok('/api/watch/restore', {'backup': json.dumps(backup)})
        self.assertIn(wid, restored['allocation_disabled'])
        detail = self.ok('/api/watch/wallet', {'wallet_id': wid})
        self.assertTrue(detail['allocation_disabled'])
        self.assertEqual(self.ok('/api/watch/allocate', intent), first)

    def test_demo_and_unknown_routes_are_unavailable_even_with_token(self):
        for path in ('/api/new', '/api/spend', '/api/deposit', '/api/node', '/api/state', '/unknown'):
            for method in ('GET', 'POST'):
                with self.subTest(path=path, method=method):
                    status, _, raw = self.request(path, {} if method == 'POST' else None, method=method)
                    self.assertEqual(status, 404, raw)
        self.assertEqual(self.store.wallets(), [])

    def test_token_host_and_page_authentication(self):
        for headers in ({'X-Token': ''}, {'X-Token': 'wrong'}, {'X-Token': '\u00e9'}, {'Host': 'evil.example'},
                        {'Host': f'127.0.0.1.evil:{self.port}'}):
            for path, body in (('/api/watch/wallets', None),
                               ('/api/watch/import', {'batch': json.dumps(self.fixture), 'label': ''})):
                self.assertEqual(self.request(path, body, headers=headers)[0], 403)
        self.assertEqual(self.request('/')[0], 403)
        self.assertEqual(self.request('/?t=wrong')[0], 403)
        self.assertEqual(self.request('/?t=%C3%A9')[0], 403)
        self.assertEqual(self.store.wallets(), [])

    def test_bounded_post_duplicate_keys_constants_and_bad_json(self):
        for raw in (b'{"wallet_id":"a","wallet_id":"b"}', b'{"x":NaN}',
                    b'{"x":Infinity}', b'[]', b'null', b'{', b'\xff'):
            self.assertEqual(self.request('/api/watch/import', raw=raw)[0], 400)
        with patch.object(web, 'MAX_REQUEST', 8):
            self.assertEqual(self.request('/api/watch/import', raw=b' ' * 9)[0], 400)
        self.assertEqual(self.request('/api/watch/import', raw=b'{}', headers={'Transfer-Encoding': 'chunked'})[0], 400)
        self.assertEqual(self.request('/api/watch/import', raw=b'', headers={'Content-Length': '-1'})[0], 400)
        self.assertEqual(self.store.wallets(), [])

    def test_static_assets_have_restrictive_csp_and_no_wallet_data(self):
        self.imported()
        for path, kind in ((f'/?t={self.app.token}', 'text/html'), ('/watch.js', 'text/javascript'), ('/watch.css', 'text/css'), ('/app.css', 'text/css')):
            status, headers, raw = self.request(path, headers={'X-Token': ''})
            self.assertEqual(status, 200)
            self.assertTrue(headers['Content-Type'].startswith(kind))
            self.assertEqual(headers['Cache-Control'], 'no-store')
            self.assertEqual(headers['Referrer-Policy'], 'no-referrer')
            self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
            self.assertIn("default-src 'none'", headers['Content-Security-Policy'])
            self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
            self.assertNotIn('unsafe-inline', headers['Content-Security-Policy'])
            self.assertNotIn(self.fixture['wallet_id'].encode(), raw)
            if kind != 'text/html':
                self.assertNotIn(self.app.token.encode(), raw)
            else:
                # Authenticated HTML includes private mode-navigation URLs.
                self.assertIn(b'aria-label="Wallet mode"', raw)
        self.assertEqual(self.request('/watch.js', headers={'Host': 'evil.example'})[0], 403)


class WatchLaunchTests(unittest.TestCase):
    def test_main_does_not_load_demo_state_or_start_solver(self):
        with ExitStack() as guards:
            directory = guards.enter_context(tempfile.TemporaryDirectory())
            blocked = [guards.enter_context(patch(name, side_effect=AssertionError(name))) for name in FORBIDDEN]
            spec = importlib.util.spec_from_file_location('pqsb_app_watch_launch_test', ROOT / 'tools' / 'pqsb_app.py')
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            for name in ('open_latest', 'saved', 'state', 'self_test', 'run_job'):
                blocked.append(guards.enter_context(patch.object(module, name, side_effect=AssertionError(name))))
            server = guards.enter_context(patch.object(module, 'ThreadingHTTPServer'))
            server.return_value.server_address = ('127.0.0.1', 12345)
            guards.enter_context(patch('sys.argv', ['pqsb_app.py', '--watch-only', '--watch-db', str(Path(directory)/'test.sqlite'), '--no-browser']))
            module.main()
            server.return_value.serve_forever.assert_called_once()
            server.return_value.server_close.assert_called_once()
            for guard in blocked:
                guard.assert_not_called()



if __name__ == '__main__':
    unittest.main()
