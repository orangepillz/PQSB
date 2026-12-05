"""Explicit watch-only HTTP capability set for the existing local PQSB app."""
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import webbrowser

from .chain import CoreRPC, scan
from .store import Store

MAX_REQUEST = 68 * 1024 * 1024
ASSETS = Path(__file__).with_name('assets')


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


class WatchApp:
    def __init__(self, store, clients, token=None):
        self.store, self.clients = store, clients
        self.token = token or secrets.token_urlsafe(32)
        self.scan_lock = threading.Lock()
        self.jobs = {}

    def detail(self, wallet_id):
        detail = self.store.wallet(wallet_id)
        observation = detail.get('observation')
        detail['observation'] = observation.get('view') if observation else None
        if detail['observation'] and time.time() - detail['observation'].get('checked_at', 0) > 120:
            detail['observation'].update(provisional=True, complete_history=False, available=0, status='stale')
        with self.scan_lock:
            detail['scan_running'] = self.jobs.get(wallet_id, False)
        return detail

    def start_scan(self, wallet_id, reset=False):
        snapshot = self.store.snapshot(wallet_id)
        network = snapshot['network']
        if network not in self.clients:
            raise ValueError('No local Core backend configured for this network')
        with self.scan_lock:
            if self.jobs.get(wallet_id):
                return {'running': True}
            self.jobs[wallet_id] = True
        def work():
            try:
                if reset:
                    self.store.clear_observation(wallet_id)
                fresh = self.store.snapshot(wallet_id)
                observed = scan(fresh, self.clients[network], max_blocks=100)
                self.store.save_observation(wallet_id, fresh['generation'], observed)
            finally:
                with self.scan_lock:
                    self.jobs[wallet_id] = False
        threading.Thread(target=work, daemon=True).start()
        return {'running': True}

    def route(self, path, body):
        if type(body) is not dict:
            raise ValueError('JSON object required')
        fields = {
            '/api/watch/wallet': {'wallet_id'}, '/api/watch/import': {'batch', 'label'},
            '/api/watch/allocate': {'wallet_id', 'role', 'request_id'},
            '/api/watch/rename': {'wallet_id', 'label'}, '/api/watch/restore': {'backup'},
            '/api/watch/scan': {'wallet_id', 'reset'},
        }
        if path not in fields:
            raise LookupError('Unavailable in watch-only mode')
        required = fields[path] - ({'reset'} if path == '/api/watch/scan' else set())
        if not required <= body.keys() or not body.keys() <= fields[path]:
            raise ValueError('Unexpected or missing public request fields')
        if path == '/api/watch/wallet':
            return self.detail(body['wallet_id'])
        if path == '/api/watch/import':
            result = self.store.import_batch(body['batch'], body['label'])
            return self.detail(result['wallet_id'])
        if path == '/api/watch/allocate':
            return self.store.allocate(body['wallet_id'], body['role'], body['request_id'])
        if path == '/api/watch/rename':
            self.store.rename(body['wallet_id'], body['label'])
            return self.detail(body['wallet_id'])
        if path == '/api/watch/restore':
            return self.store.restore(body['backup'])
        if path == '/api/watch/scan':
            if type(body.get('reset', False)) is not bool:
                raise ValueError('reset must be boolean')
            return self.start_scan(body['wallet_id'], body.get('reset', False))
        raise LookupError('Unavailable in watch-only mode')


def handler_for(app):
    class WatchHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, code, value, kind='application/json'):
            raw = value if isinstance(value, bytes) else json.dumps(value).encode()
            self.send_response(code)
            self.send_header('Content-Type', kind)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def authorized(self, page=False):
            port = self.server.server_address[1]
            if self.headers.get('Host') not in (f'127.0.0.1:{port}', f'localhost:{port}'):
                return False
            supplied = parse_qs(urlsplit(self.path).query).get('t', [''])[0] if page else self.headers.get('X-Token', '')
            return secrets.compare_digest(supplied.encode('utf-8'), app.token.encode('ascii'))

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == '/':
                if not self.authorized(True):
                    return self.send(403, {'error': 'Use the private URL printed by the app'})
                return self.send(200, (ASSETS / 'watch.html').read_bytes(), 'text/html; charset=utf-8')
            if path in ('/watch.js', '/watch.css'):
                # Static assets contain no credentials or wallet records.
                port = self.server.server_address[1]
                if self.headers.get('Host') not in (f'127.0.0.1:{port}', f'localhost:{port}'):
                    return self.send(403, {'error': 'host'})
                return self.send(200, (ASSETS / path[1:]).read_bytes(),
                                 'text/javascript; charset=utf-8' if path.endswith('.js') else 'text/css; charset=utf-8')
            if not self.authorized():
                return self.send(403, {'error': 'token or host'})
            if path == '/api/watch/wallets':
                wallets = self_summaries(app)
                return self.send(200, {'wallets': wallets, 'mode': 'watch-only', 'networks': sorted(app.clients)})
            if path == '/api/watch/backup':
                return self.send(200, app.store.backup())
            self.send(404, {'error': 'Unavailable in watch-only mode'})

        def do_POST(self):
            if not self.authorized():
                return self.send(403, {'error': 'token or host'})
            try:
                length = int(self.headers.get('Content-Length', '-1'))
                if not 0 <= length <= MAX_REQUEST or self.headers.get('Transfer-Encoding'):
                    raise ValueError('request exceeds limit or has unsupported framing')
                body = json.loads(self.rfile.read(length), object_pairs_hook=_pairs,
                                  parse_constant=lambda _: (_ for _ in ()).throw(ValueError('invalid JSON constant')))
                result = app.route(urlsplit(self.path).path, body)
                self.send(200, result)
            except LookupError:
                self.send(404, {'error': 'Wallet or action unavailable in watch-only mode'})
            except ValueError as exc:
                self.send(400, {'error': str(exc)[:240]})
            except (TypeError, UnicodeError, RecursionError):
                self.send(400, {'error': 'Invalid public request; check the file, wallet, and required fields'})
            except Exception:
                # No DB paths, RPC credentials, upstream response bodies or secret demo errors.
                self.send(409, {'error': 'Operation could not commit; no new allocation is confirmed. Retry the same request.'})
    return WatchHandler


def self_summaries(app):
    result = []
    for item in app.store.wallets():
        detail = app.detail(item['wallet_id'])
        detail.pop('vaults', None)
        result.append(detail)
    return result


def serve(db, clients, port=0, no_browser=False):
    Path(db).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    app = WatchApp(Store(db), clients)
    server = ThreadingHTTPServer(('127.0.0.1', port), handler_for(app))
    url = f'http://127.0.0.1:{server.server_address[1]}/?t={app.token}'
    print(f'PQSB COLDCARD Q watch-only: {url}\nKeep this local access URL private. Ctrl-C stops the app.', flush=True)
    if not no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
