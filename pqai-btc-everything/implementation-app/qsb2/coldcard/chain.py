"""Public-only local Core observations and explicit finalized-transaction submission.

The generic call capability stays read-only. No wallet or signing RPCs exist.
"""
import base64
import copy
from decimal import Decimal
import http.client
import json
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlsplit

GENESIS = {
    'main': '000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f',
    'regtest': '0f9188f13cb7b2c71f2a335e3a4fc328bf5beb436012afca590b1a11466e2206',
}
READ_METHODS = frozenset(('getblockchaininfo', 'getblockhash', 'getblock', 'getrawmempool', 'getrawtransaction', 'gettxout'))


def effective_view(observation, now=None):
    """Apply the shared freshness policy without mutating the scanner cache."""
    if not observation or not observation.get('view'):
        return None
    view = dict(observation['view'])
    if (time.time() if now is None else now) - view.get('checked_at', 0) > 120:
        view.update(provisional=True, complete_history=False, available=0, status='stale')
    return view


class CoreError(RuntimeError):
    pass


class CoreRPC:
    def __init__(self, network, cookie, url=None, timeout=10):
        if network not in GENESIS:
            raise ValueError('unsupported Core network')
        url = url or ('http://127.0.0.1:8332' if network == 'main' else 'http://127.0.0.1:18443')
        parsed = urlsplit(url)
        if (parsed.scheme != 'http' or parsed.hostname not in ('localhost', '127.0.0.1', '::1')
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
            raise ValueError('Core RPC must be an explicit local HTTP endpoint without credentials in URL')
        self.host = '127.0.0.1' if parsed.hostname == 'localhost' else parsed.hostname
        self.port = parsed.port or 80
        self.network, self.cookie, self.timeout = network, Path(cookie), timeout
        self._connections = threading.local()

    def close(self):
        """Close this thread's connection; other scan workers own their sockets."""
        connection = getattr(self._connections, 'connection', None)
        if connection is not None:
            connection.close()
            self._connections.connection = None

    def call(self, method, *params):
        if method not in READ_METHODS:
            raise CoreError('RPC method is outside watch-only read capabilities')
        return self._request(method, params)

    def preflight(self, raw):
        """Policy check only; never submits a transaction."""
        _transaction_bytes(raw)
        require_current(self, self.network)
        result = self._request('testmempoolaccept', ([raw.hex()],))
        if type(result) is not list or len(result) != 1 or type(result[0]) is not dict:
            raise CoreError('Malformed Core policy result')
        value = result[0]
        if type(value.get('allowed')) is not bool:
            raise CoreError('Incomplete Core policy result')
        return dict(allowed=value['allowed'], txid=_hash(value.get('txid')),
                    reason=str(value.get('reject-reason', value.get('reject-details', '')))[:240])

    def broadcast(self, raw):
        """Explicit submission; callers must first reconcile and verify the result."""
        _transaction_bytes(raw)
        require_current(self, self.network)
        return _hash(self._request('sendrawtransaction', (raw.hex(),)))

    def _request(self, method, params, reconnect=True):
        connection = getattr(self._connections, 'connection', None)
        if connection is None:
            connection = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
            self._connections.connection = connection
        try:
            # Read each call so a Core restart's rotated cookie is honored. No proxies or redirects.
            with self.cookie.open('rb') as stream:
                credential = stream.read(4097).strip()
            if not credential or len(credential) > 4096 or b':' not in credential:
                raise CoreError('Core authentication unavailable')
            body = json.dumps({'jsonrpc': '2.0', 'id': 'pqsb-watch', 'method': method, 'params': params}).encode()
            connection.request('POST', '/', body, {'Content-Type': 'application/json',
                               'Authorization': 'Basic ' + base64.b64encode(credential).decode()})
            response = connection.getresponse()
            raw = response.read(32 * 1024 * 1024 + 1)
            if len(raw) > 32 * 1024 * 1024:
                raise CoreError('Core response exceeds limit')
            if response.status != 200:
                raise CoreError('Core request unavailable or refused')
            value = json.loads(raw, parse_float=Decimal)
            if type(value) is not dict or value.get('error') is not None or value.get('id') != 'pqsb-watch' or 'result' not in value:
                raise CoreError('Core request failed; verify synchronization and block availability')
            return value['result']
        except (OSError, ValueError, http.client.HTTPException) as exc:
            self.close()
            # Core can close an idle keep-alive socket during a long Q signing
            # session. Retry transport failures once only for idempotent reads.
            # Never repeat sendrawtransaction after an ambiguous write result.
            if (reconnect and method in READ_METHODS | {'testmempoolaccept'}
                    and isinstance(exc, (OSError, http.client.HTTPException))):
                return self._request(method, params, reconnect=False)
            raise CoreError('Local Core connection or response unavailable') from None
        except BaseException:
            self.close()
            raise


def _transaction_bytes(raw):
    if type(raw) is not bytes or not 10 <= len(raw) <= 512_000:
        raise ValueError('Expected bounded finalized transaction bytes')


def require_current(rpc, network):
    """Verify identity and synchronization before payment-related node operations."""
    if network not in GENESIS or getattr(rpc, 'network', network) != network:
        raise CoreError('Core network does not match this wallet')
    info = rpc.call('getblockchaininfo')
    if (type(info) is not dict or info.get('chain') != network
            or rpc.call('getblockhash', 0) != GENESIS[network]):
        raise CoreError('Core chain/genesis does not match this wallet')
    height = info.get('blocks')
    if (type(height) is not int or height < 0 or info.get('initialblockdownload') is not False
            or type(info.get('headers')) is not int or info['headers'] != height):
        raise CoreError('Core is not fully synchronized')
    best = _hash(info.get('bestblockhash'))
    if rpc.call('getblockhash', height) != best:
        raise CoreError('Core tip changed; refresh and retry')
    return height, best


def payment_input(snapshot, rpc, outpoint, supplied_funding=None):
    """Select a fresh observed UTXO and obtain its complete public funding bytes.

    The payment builder independently parses/hashes these bytes before persisting
    any request. An explicit file can supply pruned raw data, never chain status.
    """
    if type(outpoint) is not str or not re.fullmatch(r'[0-9a-f]{64}:(0|[1-9][0-9]{0,9})', outpoint):
        raise ValueError('Invalid selected outpoint')
    txid, index = outpoint.split(':')
    vout = int(index)
    if vout > 0xffffffff:
        raise ValueError('Invalid selected output index')
    observation = snapshot.get('observation') or {}
    view = observation.get('view') or {}
    checked = view.get('checked_at')
    if (view.get('status') != 'current' or view.get('provisional') is not False
            or view.get('complete_history') is not True or type(checked) is not int
            or not 0 <= time.time() - checked <= 120):
        raise CoreError('Refresh complete wallet history before preparing a payment')
    candidates = [u for u in view.get('utxos', []) if u.get('outpoint') == outpoint]
    if len(candidates) != 1:
        raise CoreError('Selected input is not an observed unspent vault')
    coin = candidates[0]
    if coin.get('status') != 'confirmed' or coin.get('mature') is not True or coin.get('pending_spenders'):
        raise CoreError('Select a mature confirmed vault without a pending spend')
    tip = require_current(rpc, snapshot['network'])
    checkpoints = observation.get('checkpoints', [])
    if not checkpoints or tip != (len(checkpoints)-1, checkpoints[-1]):
        raise CoreError('Wallet observation is behind Core; refresh before preparing')
    current = rpc.call('gettxout', txid, vout, True)
    vault = next((v for v in snapshot['vaults'] if (v['role'], v['index']) == (coin['role'], coin['index'])), None)
    if (type(current) is not dict or vault is None or current.get('bestblock') != tip[1]
            or _sats(current.get('value')) != coin['value']
            or type(current.get('scriptPubKey')) is not dict
            or current['scriptPubKey'].get('hex') != vault['script_pubkey']
            or type(current.get('confirmations')) is not int or current['confirmations'] < 1
            or type(current.get('coinbase')) is not bool
            or (current['coinbase'] and current['confirmations'] < 100)):
        raise CoreError('Selected vault is spent or its funding observation changed')
    if supplied_funding is None:
        blockhash = _hash(coin.get('blockhash'))
        encoded = rpc.call('getrawtransaction', txid, False, blockhash)
        if type(encoded) is not str or len(encoded) > 1_024_000 or not re.fullmatch(r'(?:[0-9a-f]{2})+', encoded):
            raise CoreError('Core funding transaction is unavailable or malformed')
        raw = bytes.fromhex(encoded)
    else:
        raw = supplied_funding
    _transaction_bytes(raw)
    if require_current(rpc, snapshot['network']) != tip:
        raise CoreError('Chain changed while reading funding; refresh and retry')
    return dict(coin), raw, vout


def _hash(value):
    if type(value) is not str or not re.fullmatch('[0-9a-f]{64}', value):
        raise CoreError('invalid Core hash')
    return value


def _sats(value):
    try:
        number = Decimal(str(value)) * 100_000_000
        if not number.is_finite() or number != number.to_integral_value() or not 0 <= number <= 21_000_000 * 100_000_000:
            raise ValueError()
        return int(number)
    except (ValueError, ArithmeticError):
        raise CoreError('invalid Core monetary amount') from None


def _record(tx, height, blockhash):
    inputs, outputs = [], []
    for item in tx['vin']:
        if 'coinbase' not in item:
            if type(item['vout']) is not int or not 0 <= item['vout'] <= 0xffffffff:
                raise CoreError('invalid Core outpoint')
            inputs.append(f"{_hash(item['txid'])}:{item['vout']}")
    for index, item in enumerate(tx['vout']):
        code = item['scriptPubKey']['hex']
        if item['n'] != index or type(code) is not str or len(code) > 20_000 or not re.fullmatch('(?:[0-9a-f]{2})*', code):
            raise CoreError('invalid Core output')
        outputs.append({'value': _sats(item['value']), 'script': code})
    return dict(txid=_hash(tx['txid']), inputs=inputs, outputs=outputs,
                coinbase=any('coinbase' in v for v in tx['vin']), height=height,
                blockhash=blockhash, status='confirmed' if height is not None else 'pending')


def _owned(records, scripts, active_only=True):
    result = {}
    for record in records.values():
        if active_only and record['status'] not in ('confirmed', 'pending'):
            continue
        for n, output in enumerate(record['outputs']):
            if output['script'] in scripts:
                result[f"{record['txid']}:{n}"] = (record, output, scripts[output['script']])
    return result


def _view(state, scripts):
    records = state['records']
    owned = _owned(records, scripts)
    spent, all_spenders = {}, {}
    for record in records.values():
        for point in record['inputs']:
            all_spenders.setdefault(point, []).append(record['txid'])
            if record['status'] in ('confirmed', 'pending'):
                spent.setdefault(point, []).append(record)
    utxos, history = [], []
    confirmed = pending = available = pending_spend = immature = 0
    for point, (record, output, coordinate) in owned.items():
        spenders = spent.get(point, [])
        if any(r['status'] == 'confirmed' for r in spenders):
            continue
        confirmations = len(state['checkpoints']) - record['height'] if record['height'] is not None else 0
        mature = not record['coinbase'] or confirmations >= 100
        if record['status'] == 'confirmed':
            confirmed += output['value']
            if not mature:
                immature += output['value']
            elif not spenders:
                available += output['value']
        else:
            pending += output['value']
        if spenders:
            pending_spend += output['value']
        utxos.append(dict(outpoint=point, value=output['value'], role=coordinate[0], index=coordinate[1],
                          status=record['status'], confirmations=confirmations, mature=mature,
                          pending_spenders=[r['txid'] for r in spenders], blockhash=record['blockhash']))
    for record in records.values():
        status = record['status']
        rivals = sorted({r['txid'] for p in record['inputs'] for r in spent.get(p, []) if r['txid'] != record['txid']})
        if rivals and status not in ('confirmed', 'pending'):
            status = 'conflicted'
        history.append(dict(txid=record['txid'], status=status, height=record['height'],
                            blockhash=record['blockhash'], conflicts=rivals,
                            received=sum(o['value'] for o in record['outputs'] if o['script'] in scripts)))
    return dict(status=state['status'], error=state.get('error'), checked_at=state.get('checked_at'),
                scanned_height=len(state['checkpoints']) - 1, tip_height=state.get('tip_height'),
                complete_history=state['status'] == 'current', provisional=state['status'] != 'current',
                confirmed=confirmed, pending=pending, available=available if state['status'] == 'current' else 0,
                pending_spend=pending_spend, immature=immature, utxos=utxos,
                history=sorted(history, key=lambda r: (r['height'] if r['height'] is not None else 1 << 40, r['txid']), reverse=True))


def scan(snapshot, rpc, max_blocks=100, max_mempool=20_000):
    """Advance a persisted public observation, fetching no private wallet state.

    Always starts history at genesis. Imports invalidate cached coverage. Caller
    serializes scans per wallet and saves by generation CAS; no allocation changes.
    """
    if type(max_blocks) is not int or not 1 <= max_blocks <= 2000:
        raise ValueError('scan chunk must be 1..2000 blocks')
    tracked = snapshot.get('tracked_outpoints', ())
    if type(tracked) not in (list,tuple,set) or len(tracked)>4096:
        raise ValueError('tracked funding inputs must be a bounded collection')
    for point in tracked:
        if (type(point) is not str or not re.fullmatch(r'[0-9a-f]{64}:(0|[1-9][0-9]{0,9})',point)
                or int(point.split(':')[1])>0xffffffff):
            raise ValueError('invalid tracked funding outpoint')
    tracked=set(tracked)
    network = snapshot['network']
    scripts = {v['script_pubkey']: (v['role'], v['index']) for v in snapshot['vaults']}
    state = copy.deepcopy(snapshot.get('observation') or dict(checkpoints=[], records={}))
    if tracked - set(state.get('tracked_outpoints', ())):
        # Earlier scans did not retain unrelated external spends. New funding
        # input tracking therefore requires complete historical coverage again.
        state['checkpoints'] = []
    state['tracked_outpoints'] = sorted(tracked)
    state['status'], state['error'] = 'scanning', None
    try:
        info = rpc.call('getblockchaininfo')
        if info['chain'] != network or rpc.call('getblockhash', 0) != GENESIS[network]:
            raise CoreError('Core chain/genesis does not match this wallet')
        tip = info['blocks']
        if type(tip) is not int or tip < 0:
            raise CoreError('invalid Core tip')
        state['tip_height'] = tip
        hashes = state['checkpoints']
        while hashes and (len(hashes) - 1 > tip or rpc.call('getblockhash', len(hashes) - 1) != hashes[-1]):
            hashes.pop()
        for record in state['records'].values():
            if record['height'] is not None and record['height'] >= len(hashes):
                record.update(height=None, blockhash=None, status='orphaned')
        known = _owned(state['records'], scripts)
        for height in range(len(hashes), min(tip + 1, len(hashes) + max_blocks)):
            if info.get('pruned') and height < info.get('pruneheight', 0) and height != 0:
                raise CoreError('Required historical block is pruned; use an archival Core node')
            blockhash = _hash(rpc.call('getblockhash', height))
            block = rpc.call('getblock', blockhash, 2)
            if (block['hash'] != blockhash or block['height'] != height
                    or (height and block.get('previousblockhash') != hashes[-1])):
                raise CoreError('Chain changed during scan; retry')
            changes = {}
            local_known = set(known) | tracked
            for tx in block['tx']:
                record = _record(tx, height, blockhash)
                owned_outputs = {f"{record['txid']}:{n}" for n, o in enumerate(record['outputs']) if o['script'] in scripts}
                if owned_outputs or any(p in local_known for p in record['inputs']):
                    changes[record['txid']] = record
                    local_known.update(owned_outputs)
            if rpc.call('getblockhash', height) != blockhash:
                raise CoreError('Chain changed during scan; retry')
            state['records'].update(changes)
            hashes.append(blockhash)
            known = _owned(state['records'], scripts)
        if len(hashes) == tip + 1:
            ids = rpc.call('getrawmempool')
            if type(ids) is not list or len(ids) > max_mempool:
                raise CoreError('Mempool exceeds scan limit; pending balances are unknown')
            pool = {}
            for txid in ids:
                txid = _hash(txid)
                record = _record(rpc.call('getrawtransaction', txid, True), None, None)
                if record['txid'] != txid:
                    raise CoreError('Core returned the wrong mempool transaction')
                pool[txid] = record
            latest = rpc.call('getblockchaininfo')
            if latest['blocks'] != tip or latest['bestblockhash'] != hashes[-1]:
                raise CoreError('Chain changed during mempool observation; retry')
            # Replace mempool observations only after a complete successful refresh.
            for record in state['records'].values():
                if record['status'] == 'pending':
                    record['status'] = 'dropped-or-unknown'
            # Two passes support arbitrary ordering, including child-before-parent.
            all_owned = set(known) | set(_owned(pool, scripts)) | tracked
            for txid, record in pool.items():
                if any(o['script'] in scripts for o in record['outputs']) or any(p in all_owned for p in record['inputs']):
                    state['records'][txid] = record
            state['status'] = 'current' if not latest['initialblockdownload'] and latest['headers'] == tip else 'node-syncing'
    except (CoreError, KeyError, TypeError, ValueError) as exc:
        state['status'] = 'unavailable'
        state['error'] = str(exc) if isinstance(exc, CoreError) else 'Malformed Core observation'
    state['checked_at'] = int(time.time())
    state['view'] = _view(state, scripts)
    return state
