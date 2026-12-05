import copy
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from qsb2.coldcard.chain import CoreRPC, CoreError, GENESIS, scan, _sats

SCRIPT = '0020' + 'aa' * 32


def hashed(n):
    return f'{n:064x}'


def transaction(n, outputs=(), inputs=(), coinbase=False):
    return dict(txid=hashed(n), vin=[{'coinbase': '00'}] if coinbase else
                [{'txid': hashed(t), 'vout': i} for t, i in inputs],
                vout=[dict(n=i, value=Decimal(sats) / 100_000_000, scriptPubKey={'hex': code})
                      for i, (sats, code) in enumerate(outputs)])


class FakeCore:
    def __init__(self):
        self.blocks = [dict(hash=GENESIS['regtest'], height=0, tx=[])]
        self.pool = {}
        self.ibd = False
        self.pruneheight = 0
        self.fail = None
        self.calls = []

    def block(self, transactions=(), identity=None):
        height = len(self.blocks)
        self.blocks.append(dict(hash=hashed(identity or height), height=height,
                                previousblockhash=self.blocks[-1]['hash'], tx=list(transactions)))

    def call(self, method, *params):
        self.calls.append(method)
        if method == self.fail:
            raise CoreError('injected unavailable')
        if method == 'getblockchaininfo':
            return dict(chain='regtest', blocks=len(self.blocks)-1, headers=len(self.blocks)-1,
                        bestblockhash=self.blocks[-1]['hash'], initialblockdownload=self.ibd,
                        pruned=bool(self.pruneheight), pruneheight=self.pruneheight)
        if method == 'getblockhash':
            return self.blocks[params[0]]['hash']
        if method == 'getblock':
            self.assert_verbosity(params)
            return next(b for b in self.blocks if b['hash'] == params[0])
        if method == 'getrawmempool':
            return list(self.pool)
        if method == 'getrawtransaction':
            return self.pool[params[0]]
        raise AssertionError('unexpected/private RPC ' + method)

    def assert_verbosity(self, params):
        assert params[1] == 2


def snapshot(observation=None):
    return dict(network='regtest', generation=1, observation=observation,
                vaults=[dict(script_pubkey=SCRIPT, role='receive', index='0')])


class ChainTests(unittest.TestCase):
    def test_incremental_confirmed_pending_spend_and_history(self):
        core = FakeCore()
        core.block([transaction(10, [(10000, SCRIPT)])])
        first = scan(snapshot(), core, max_blocks=1)
        self.assertEqual(first['view']['status'], 'scanning')
        self.assertTrue(first['view']['provisional'])
        state = scan(snapshot(first), core)
        self.assertEqual(state['view']['confirmed'], 10000)
        self.assertEqual(state['view']['available'], 10000)
        core.pool[hashed(20)] = transaction(20, [(9000, '51')], [(10, 0)])
        state = scan(snapshot(state), core)
        self.assertEqual(state['view']['pending_spend'], 10000)
        self.assertEqual(state['view']['available'], 0)
        core.block([core.pool.pop(hashed(20))])
        state = scan(snapshot(state), core)
        self.assertEqual(state['view']['confirmed'], 0)
        self.assertEqual(len(state['view']['history']), 2)

    def test_same_block_and_out_of_order_mempool(self):
        parent = transaction(10, [(10000, SCRIPT)])
        child = transaction(11, [(9999, '51')], [(10, 0)])
        core = FakeCore()
        core.pool = {hashed(11): child, hashed(10): parent}
        state = scan(snapshot(), core)
        self.assertEqual(state['view']['pending'], 10000)
        self.assertEqual(state['view']['pending_spend'], 10000)
        core.pool.clear()
        core.block([parent, child])
        state = scan(snapshot(state), core)
        self.assertEqual(state['view']['confirmed'], 0)

    def test_deep_reorg_replacement_and_mempool_eviction(self):
        core = FakeCore()
        core.block([transaction(10, [(10000, SCRIPT)])])
        for _ in range(15):
            core.block()
        core.pool[hashed(20)] = transaction(20, [], [(10, 0)])
        state = scan(snapshot(), core)
        core.pool.clear()
        state = scan(snapshot(state), core)
        self.assertEqual(state['records'][hashed(20)]['status'], 'dropped-or-unknown')
        core.blocks = core.blocks[:2]
        core.block([transaction(21, [], [(10, 0)])], 100)
        state = scan(snapshot(state), core)
        statuses = {h['txid']: h['status'] for h in state['view']['history']}
        self.assertEqual(statuses[hashed(20)], 'conflicted')
        self.assertEqual(state['view']['confirmed'], 0)
        core.blocks = core.blocks[:1]
        core.block(identity=200)
        state = scan(snapshot(state), core)
        self.assertEqual(state['records'][hashed(10)]['status'], 'orphaned')
        self.assertEqual(state['view']['confirmed'], 0)

    def test_pruning_outage_and_ibd_are_not_verified_absence(self):
        core = FakeCore()
        core.block([transaction(10, [(10000, SCRIPT)])])
        state = scan(snapshot(), core)
        core.fail = 'getblockchaininfo'
        failed = scan(snapshot(state), core)
        self.assertEqual(failed['view']['confirmed'], 10000)
        self.assertEqual(failed['view']['available'], 0)
        self.assertTrue(failed['view']['provisional'])
        core.fail = None
        core.ibd = True
        self.assertEqual(scan(snapshot(state), core)['view']['status'], 'node-syncing')
        core.pruneheight = 2
        self.assertIn('pruned', scan(snapshot(), core)['view']['error'])
        self.assertEqual(scan(snapshot(state), core)['view']['confirmed'], 10000)

    def test_coinbase_maturity_multiple_outputs_and_new_coverage(self):
        core = FakeCore()
        core.block([transaction(10, [(100, SCRIPT), (200, SCRIPT)], coinbase=True)])
        state = scan(snapshot(), core)
        self.assertEqual(state['view']['immature'], 300)
        self.assertEqual(state['view']['available'], 0)
        for _ in range(99):
            core.block()
        state = scan(snapshot(state), core)
        self.assertEqual(state['view']['available'], 300)
        self.assertEqual(len(state['view']['utxos']), 2)
        fresh = scan(snapshot(), core, max_blocks=1)
        self.assertFalse(fresh['view']['complete_history'])

    def test_chain_identity_mempool_limit_and_fractional_amount(self):
        core = FakeCore()
        wrong = snapshot(); wrong['network'] = 'main'
        self.assertIn('chain/genesis', scan(wrong, core)['view']['error'])
        core.pool = {hashed(10): transaction(10)}
        self.assertIn('limit', scan(snapshot(), core, max_mempool=0)['view']['error'])
        for value in ('0.000000001', '-1', 'NaN', 'Infinity', '21000001'):
            with self.assertRaises(CoreError):
                _sats(value)
        self.assertEqual(_sats('0.00000001'), 1)

    def test_rpc_local_capabilities_credentials_and_no_redirects(self):
        for url in ('https://127.0.0.1', 'http://example.com', 'http://127.0.0.1.evil',
                    'http://user:pass@127.0.0.1', 'http://127.0.0.1/wallet/foo'):
            with self.assertRaises(ValueError):
                CoreRPC('regtest', '/not/a/cookie', url)
        client = CoreRPC('regtest', '/not/a/cookie')
        for method in ('createwallet', 'getnewaddress', 'signrawtransactionwithwallet', 'sendrawtransaction'):
            with self.assertRaises(CoreError):
                client.call(method)
        with self.assertRaisesRegex(CoreError, '^Local Core connection or response unavailable$'):
            client.call('getblockchaininfo')
        with tempfile.TemporaryDirectory() as folder:
            cookie = Path(folder) / '.cookie'; cookie.write_text('secret:user')
            client = CoreRPC('regtest', cookie)
            with patch('http.client.HTTPConnection') as connection:
                response = connection.return_value.getresponse.return_value
                response.status = 302; response.read.return_value = b''
                with self.assertRaises(CoreError):
                    client.call('getblockchaininfo')
                self.assertEqual(connection.return_value.request.call_count, 1)


if __name__ == '__main__':
    unittest.main()
