"""Explicit watch-only HTTP capability set for the existing local PQSB app."""
import json
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import webbrowser

from .chain import CoreRPC, CoreError, scan, payment_input
from .payment import ConsensusVerifier, parse_transaction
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


def binary_hex(value, maximum=512_000):
    if type(value) is not str or not 0 < len(value) <= maximum*2 or not re.fullmatch(r'(?:[0-9a-fA-F]{2})+', value):
        raise ValueError('Expected bounded binary data encoded as hexadecimal')
    return bytes.fromhex(value)


class WatchApp:
    def __init__(self, store, clients, token=None, verifier=None):
        self.store, self.clients = store, clients
        self.verifier = verifier
        self.token = token or secrets.token_urlsafe(32)
        self.scan_lock = threading.Lock()
        self.jobs = {}
        self.bulk_jobs = {}

    def detail(self, wallet_id):
        detail = self.store.wallet(wallet_id)
        detail['observation'] = detail.pop('observation_view')
        with self.scan_lock:
            detail['scan_running'] = self.jobs.get(wallet_id, False)
        detail['payments'] = self.store.payments(wallet_id)
        detail['fundings'] = self.store.fundings(wallet_id)
        detail['verification_configured'] = self.verifier is not None
        return detail

    def selected_request(self, body):
        if body['flow'] not in ('payment', 'funding'):
            raise ValueError('Select a payment or funding request')
        record = getattr(self.store, body['flow'])(body['request_id'])
        if record['wallet_id'] != body['wallet_id']:
            raise ValueError('Request does not belong to the selected wallet')
        return record

    def funding_outpoints(self, request_id):
        tx = parse_transaction(self.store.funding_result(request_id))
        return {i['prevout'][:32][::-1].hex()+':'+str(int.from_bytes(i['prevout'][32:],'little'))
                for i in tx['inputs']}

    def sync_requests(self, wallet_id, observed):
        # Only a complete fresh observation can revise transaction status. The
        # immutable signing reservation and authorized bytes are never cleared.
        if observed.get('status') != 'current':
            return
        records = observed['records']
        for flow, values in (('payment', self.store.payments(wallet_id)), ('funding', self.store.fundings(wallet_id))):
            for request in values:
                if not request['verified']:
                    continue
                transaction = records.get(request['txid'])
                status, blockhash = 'authorized', None
                if transaction and transaction['status'] == 'confirmed':
                    status, blockhash = 'confirmed', transaction['blockhash']
                elif transaction and transaction['status'] == 'pending':
                    status = 'broadcast'
                else:
                    points = {request['outpoint']} if flow == 'payment' else self.funding_outpoints(request['request_id'])
                    if any(points.intersection(t['inputs']) and t['status'] in ('confirmed', 'pending') for t in records.values()):
                        status = 'conflicted'
                getattr(self.store, 'mark_'+flow)(request['request_id'], status, request['txid'], blockhash)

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
                fresh['tracked_outpoints'] = sorted({point for request in self.store.fundings(wallet_id)
                    if request['verified'] for point in self.funding_outpoints(request['request_id'])})
                observed = scan(fresh, self.clients[network], max_blocks=100)
                if self.store.save_observation(wallet_id, fresh['generation'], observed):
                    self.sync_requests(wallet_id, observed)
            finally:
                with self.scan_lock:
                    self.jobs[wallet_id] = False
                close = getattr(self.clients[network], 'close', None)
                if close: close()
        threading.Thread(target=work, daemon=True).start()
        return {'running': True}

    def bulk_status(self, network):
        if network not in ('main','regtest'): raise ValueError('Unsupported network')
        with self.scan_lock:
            job = self.bulk_jobs.get(network)
            if not job: return dict(network=network,running=False,status='idle')
            view = dict(job['view'])
            generations = dict(job.get('completed_generations', {}))
        if view['status'] == 'complete':
            current = {w['wallet_id']:w['generation'] for w in self.store.wallet_index()
                       if w['network']==network and w['derivation_version']==2 and w['allocation_disabled']}
            if current != generations or time.time()-view.get('checked_at',0)>120:
                view.update(status='refresh-required',message='Previous scan completed; coverage changed or aged. Resume to refresh.')
        return view

    def cancel_bulk(self, network):
        if network not in ('main','regtest'): raise ValueError('Unsupported network')
        with self.scan_lock:
            job = self.bulk_jobs.get(network)
            if job and job['view']['running']:
                job['cancel'].set();job['view']['status']='canceling'
        return self.bulk_status(network)

    def start_bulk(self, network):
        from .bulk_scan import scan_batch, MAX_WALLETS, MAX_VAULTS
        if network not in ('main','regtest') or network not in self.clients:
            raise ValueError('No local Core backend configured for this network')
        selected = [w for w in self.store.wallet_index() if w['network']==network
                    and w['derivation_version']==2 and w['allocation_disabled']]
        if not 1 <= len(selected) <= MAX_WALLETS or sum(w['vault_count'] for w in selected)>MAX_VAULTS:
            raise ValueError('Import 1..104 recovery wallets with at most 3328 vaults for one network')
        ids = [w['wallet_id'] for w in selected]
        with self.scan_lock:
            prior = self.bulk_jobs.get(network)
            if prior and prior['view']['running']: return dict(prior['view'])
            if any(self.jobs.get(w) for w in ids):
                raise ValueError('A selected wallet scan is already running; wait before starting recovery scan')
            job = dict(cancel=threading.Event(),view=dict(network=network,running=True,status='scanning',
                rounds=0,total_wallets=len(ids),completed_wallets=0,body_fetches=0,body_cache_hits=0))
            self.bulk_jobs[network]=job
            for wid in ids:self.jobs[wid]=True
        def update(**values):
            with self.scan_lock:job['view'].update(values)
        def progress(event):
            update(completed_wallets=event['completed_wallets'],wallet_id=event['wallet_id'],
                   scanned_height=event['scanned_height'],tip_height=event['tip_height'])
        def tracked(snapshot):
            return sorted({point for r in self.store.fundings(snapshot['wallet_id']) if r['verified']
                           for point in self.funding_outpoints(r['request_id'])})
        def work():
            previous=None
            try:
                while not job['cancel'].is_set():
                    update(completed_wallets=0)
                    result=scan_batch(self.store,ids,self.clients[network],cancel=job['cancel'].is_set,
                                      progress=progress,tracked_outpoints=tracked)
                    update(rounds=job['view']['rounds']+1,
                           body_fetches=job['view']['body_fetches']+result['body_fetches'],
                           body_cache_hits=job['view']['body_cache_hits']+result['body_cache_hits'])
                    for wid,item in result['wallets'].items():
                        if item['saved'] and (self.store.payments(wid) or self.store.fundings(wid)):
                            self.sync_requests(wid,self.store.snapshot(wid)['observation'])
                    if result['canceled'] or job['cancel'].is_set():update(status='canceled');break
                    if result['changed_generations']:update(status='changed',message='Imported coverage changed; resume to scan the new range');break
                    if result['complete']:
                        with self.scan_lock:
                            job['completed_generations']={w:v['generation'] for w,v in result['wallets'].items()}
                            job['view'].update(status='complete',completed_at=int(time.time()),
                                checked_at=min(v['checked_at'] for v in result['wallets'].values()))
                        break
                    if any(v['status'] in ('unavailable','node-syncing') for v in result['wallets'].values()):
                        update(status='unavailable',message='Core history, synchronization or scan budget unavailable; inspect wallet status and retry');break
                    fingerprint=(result['round_start'],tuple((w,v['scanned_height']) for w,v in result['wallets'].items()))
                    if fingerprint==previous:
                        update(status='paused',message='No further common progress; retry after checking Core');break
                    previous=fingerprint
                else:update(status='canceled')
            except Exception:
                update(status='unavailable',message='Recovery scan stopped; saved coverage remains available for retry')
            finally:
                with self.scan_lock:
                    job['view']['running']=False
                    for wid in ids:self.jobs[wid]=False
                close = getattr(self.clients[network], 'close', None)
                if close: close()
        worker=threading.Thread(target=work,daemon=True)
        try:worker.start()
        except BaseException:
            with self.scan_lock:
                job['view'].update(running=False,status='unavailable')
                for wid in ids:self.jobs[wid]=False
            raise
        return self.bulk_status(network)

    def route(self, path, body):
        if type(body) is not dict:
            raise ValueError('JSON object required')
        fields = {
            '/api/watch/discovery/scan': {'network'},
            '/api/watch/discovery/scan/status': {'network'},
            '/api/watch/discovery/scan/cancel': {'network'},
            '/api/watch/discovery/plan': {'network','account_start','account_count','start','count'},
            '/api/watch/discovery/request': {'request'},
            '/api/watch/wallet': {'wallet_id'}, '/api/watch/import': {'batch', 'label'},
            '/api/watch/discovery/import': {'batch','label'},
            '/api/watch/allocate': {'wallet_id', 'role', 'request_id'},
            '/api/watch/rename': {'wallet_id', 'label'}, '/api/watch/restore': {'backup'},
            '/api/watch/scan': {'wallet_id', 'reset'},
            '/api/watch/payment/prepare': {'wallet_id','outpoint','recipient','amount','fee','change','request_id','funding_hex'},
            '/api/watch/funding/prepare': {'wallet_id','role','index','template_hex','previous_hex','amount','fee','external_change_address','request_id'},
        }
        request_fields = {'wallet_id','request_id','flow'}
        for action in ('get','psbt','cancel','preflight','broadcast','reverify'):
            fields['/api/watch/request/'+action] = request_fields
        fields['/api/watch/request/result'] = request_fields | {'type','hex'}
        fields['/api/watch/request/export'] = request_fields | {'type'}
        if path not in fields:
            raise LookupError('Unavailable in watch-only mode')
        optional = {'/api/watch/scan': {'reset'}, '/api/watch/payment/prepare': {'funding_hex'}}
        required = fields[path] - optional.get(path,set())
        if not required <= body.keys() or not body.keys() <= fields[path]:
            raise ValueError('Unexpected or missing public request fields')
        if path == '/api/watch/discovery/scan': return self.start_bulk(body['network'])
        if path == '/api/watch/discovery/scan/status': return self.bulk_status(body['network'])
        if path == '/api/watch/discovery/scan/cancel': return self.cancel_bulk(body['network'])
        if path == '/api/watch/discovery/plan':
            from .discovery import plan
            return {'requests':plan(**body),'authority':'Discovery only; no signing authority'}
        if path == '/api/watch/discovery/request':
            from .discovery import encode_request
            return {'type':'J','hex':encode_request(body['request']).hex()}
        if path == '/api/watch/wallet':
            return self.detail(body['wallet_id'])
        if path == '/api/watch/discovery/import':
            from .public import parse_public, encode_public
            batch=parse_public(body['batch'])
            if batch['derivation_version']!=2: raise ValueError('Discovery import requires v2; v1 needs original public metadata')
            result=self.store.import_batch(encode_public(batch),body['label'],recovery=True)
            return self.detail(result['wallet_id'])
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
        if path == '/api/watch/payment/prepare':
            supplied = binary_hex(body['funding_hex']) if body.get('funding_hex') else None
            prior = self.store.retry_payment(body['request_id'],wallet_id=body['wallet_id'],outpoint=body['outpoint'],
                recipient=body['recipient'],amount=body['amount'],fee=body['fee'],change=body['change'],funding_tx=supplied)
            if prior is not None:
                return prior
            snapshot = self.store.snapshot(body['wallet_id'])
            rpc = self.clients.get(snapshot['network'])
            if rpc is None:
                raise ValueError('Configure local Core for this wallet network')
            coin, raw, vout = payment_input(snapshot, rpc, body['outpoint'], supplied)
            return self.store.prepare_payment(body['wallet_id'], coin['role'], coin['index'],
                funding_tx=raw, vout=vout, recipient=body['recipient'], amount=body['amount'], fee=body['fee'],
                request_id=body['request_id'], change=body['change'], expected_outpoint=body['outpoint'])
        if path == '/api/watch/funding/prepare':
            if type(body['previous_hex']) is not list or len(body['previous_hex']) > 256:
                raise ValueError('Previous transactions must be a bounded list')
            return self.store.prepare_funding(body['wallet_id'],body['role'],body['index'],
                template_psbt=binary_hex(body['template_hex']), previous_txs=[binary_hex(v) for v in body['previous_hex']],
                amount=body['amount'],fee=body['fee'],external_change_address=body['external_change_address'],request_id=body['request_id'])
        if path.startswith('/api/watch/request/'):
            record = self.selected_request(body)
            flow, request_id = body['flow'], body['request_id']
            action = path.rsplit('/',1)[1]
            if action == 'get': return record
            if action == 'psbt':
                raw = getattr(self.store,flow+'_request')(request_id)
                return {'type':'P','hex':raw.hex()}
            if action == 'cancel': return getattr(self.store,'cancel_'+flow)(request_id)
            if action == 'reverify':
                if self.verifier is None: raise ValueError('Configure --watch-consensus-verifier first')
                method = self.store.reverify_saved_result if flow == 'payment' else self.store.reverify_saved_funding
                return method(request_id,self.verifier)
            if action == 'result':
                if self.verifier is None:
                    raise ValueError('Configure --watch-consensus-verifier before accepting signed results')
                method = self.store.accept_result if flow == 'payment' else self.store.accept_funding_result
                return method(request_id,binary_hex(body['hex']),body['type'],self.verifier)
            if action == 'export':
                if body['type'] not in ('P','T'): raise ValueError('Result must be PSBT P or transaction T')
                return {'type':body['type'],'hex':getattr(self.store,flow+'_result')(request_id,body['type']).hex()}
            raw = getattr(self.store,flow+'_result')(request_id)
            wallet = self.store.wallet(body['wallet_id'])
            rpc = self.clients.get(wallet['network'])
            if rpc is None: raise ValueError('Configure local Core for this network')
            if action == 'preflight':
                checked = rpc.preflight(raw)
                if checked['txid'] != record['txid']:
                    raise CoreError('Core policy result does not match the selected transaction')
                return checked
            # Legacy requires an explicit miner workflow. Do not silently send
            # its nonstandard funding or spend through ordinary relay.
            if wallet['construction'] != 'segwit-pins' or flow != 'payment':
                raise ValueError('Legacy requires separate nonstandard miner submission; export the verified transaction')
            checked = rpc.preflight(raw)
            if not checked['allowed'] or checked['txid'] != record['txid']:
                raise ValueError('Core did not accept this transaction: '+checked['reason'])
            txid = rpc.broadcast(raw)
            if txid != record['txid']:
                raise CoreError('Core returned a different transaction identifier')
            return self.store.mark_payment(request_id,'broadcast',txid)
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
            self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; worker-src 'self'; media-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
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
            if path in ('/', '/hardware'):
                if not self.authorized(True):
                    return self.send(403, {'error': 'Use the private URL printed by the app'})
                from qsb2.app_shell import render_shell
                page = render_shell((ASSETS / 'watch.html').read_text(), 'hardware', getattr(app, 'software_token', None), app.token)
                return self.send(200, page.encode(), 'text/html; charset=utf-8')
            if path in ('/watch.js', '/watch.css', '/app.css', '/transport.js', '/transport.css',
                        '/vendor/transport-primitives.js', '/vendor/qr-scanner.min.js',
                        '/vendor/qr-scanner-worker.min.js', '/vendor/qr-scanner-worker-code.js'):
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
                path = urlsplit(self.path).path
                limit = (4 * 1024 * 1024 if path == '/api/watch/discovery/import' else 4096) if path.startswith('/api/watch/discovery/') else MAX_REQUEST
                if not 0 <= length <= limit or self.headers.get('Transfer-Encoding'):
                    raise ValueError('request exceeds limit or has unsupported framing')
                body = json.loads(self.rfile.read(length), object_pairs_hook=_pairs,
                                  parse_constant=lambda _: (_ for _ in ()).throw(ValueError('invalid JSON constant')))
                result = app.route(urlsplit(self.path).path, body)
                self.send(200, result)
            except LookupError:
                self.send(404, {'error': 'Wallet or action unavailable in watch-only mode'})
            except ValueError as exc:
                self.send(400, {'error': str(exc)[:240]})
            except CoreError as exc:
                self.send(409, {'error': str(exc)[:240]})
            except (TypeError, UnicodeError, RecursionError):
                self.send(400, {'error': 'Invalid public request; check the file, wallet, and required fields'})
            except Exception:
                # No DB paths, RPC credentials, upstream response bodies or secret demo errors.
                self.send(409, {'error': 'Operation could not commit; no new allocation is confirmed. Retry the same request.'})
    return WatchHandler


def self_summaries(app):
    result = []
    for item in app.store.wallet_index():
        detail = app.detail(item['wallet_id'])
        detail.pop('vaults', None)
        result.append(detail)
    return result


def serve(db, clients, port=0, no_browser=False, *, verifier_path=None):
    Path(db).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    app = WatchApp(Store(db), clients, verifier=ConsensusVerifier(verifier_path) if verifier_path else None)
    server = ThreadingHTTPServer(('127.0.0.1', port), handler_for(app))
    url = f'http://127.0.0.1:{server.server_address[1]}/?t={app.token}'
    print(f'PQSB hardware wallet: {url}\nKeep this local access URL private. Ctrl-C stops the app.', flush=True)
    if not no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
