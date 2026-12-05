"""Deterministic observation failures: stale data must not become verified absence."""
import unittest

from qsb2.coldcard.chain import CoreError, scan
from test_chain import FakeCore, SCRIPT, hashed, snapshot, transaction


class ChainRegressionTests(unittest.TestCase):
    def test_offline_preserves_pending_balance_provisionally(self):
        core = FakeCore()
        core.pool[hashed(10)] = transaction(10, [(12345, SCRIPT)])
        old = scan(snapshot(), core)
        core.fail = 'getblockchaininfo'
        state = scan(snapshot(old), core)
        self.assertEqual(state['view']['status'], 'unavailable')
        self.assertTrue(state['view']['provisional'])
        self.assertEqual(state['view']['pending'], 12345)
        self.assertEqual(state['view']['available'], 0)
        self.assertEqual(old['view']['status'], 'current')

    def test_disappearing_mempool_transaction_is_not_verified_absence(self):
        core = FakeCore()
        core.pool[hashed(10)] = transaction(10, [(54321, SCRIPT)])
        old = scan(snapshot(), core)
        core.fail = 'getrawtransaction'
        state = scan(snapshot(old), core)
        self.assertEqual(state['view']['status'], 'unavailable')
        self.assertEqual(state['view']['pending'], 54321)
        core.fail = None
        core.pool.clear()
        state = scan(snapshot(state), core)
        self.assertEqual(state['view']['status'], 'current')
        self.assertEqual(state['view']['pending'], 0)
        self.assertEqual(state['records'][hashed(10)]['status'], 'dropped-or-unknown')

    def test_tip_changes_during_mempool_scan(self):
        core = FakeCore()
        original = core.call
        calls = 0
        def call(method, *params):
            nonlocal calls
            if method == 'getblockchaininfo':
                calls += 1
                if calls == 2:
                    core.block(identity=999)
            return original(method, *params)
        core.call = call
        state = scan(snapshot(), core)
        self.assertEqual(state['view']['status'], 'unavailable')
        self.assertFalse(state['view']['complete_history'])
        self.assertIn('changed', state['view']['error'])
        state = scan(snapshot(state), core)
        self.assertEqual(state['view']['status'], 'current')
        self.assertEqual(state['view']['scanned_height'], 1)


if __name__ == '__main__':
    unittest.main()
