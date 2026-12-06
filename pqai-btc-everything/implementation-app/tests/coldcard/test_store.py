"""Persistence fault tests using public-only, unfundable synthetic commitments."""
import concurrent.futures
from contextlib import closing
import copy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from qsb2.coldcard import public
from qsb2.coldcard.store import Store

FIXTURE = json.loads(Path(__file__).with_name('public-v1-vectors.json').read_text())[0]


def batch(indices=(0, 1, 2), *, account=None, role='receive', salt='a'):
    b = copy.deepcopy(FIXTURE)
    if account is not None:
        b['account'] = account
    b['wallet_id'] = public.wallet_identity(b['network'], b['construction'], b['profile'], b['account'], b['wallet_tag'])
    template = b['vaults'][0]
    b['vaults'] = []
    for i in indices:
        v = copy.deepcopy(template)
        v.update(index=str(i), role=role)
        v['scalar_commitments'] = [[hashlib.sha256(f'{salt}/{role}/{i}/{j}'.encode()).digest()[:20].hex() for j in range(79)]]
        b['vaults'].append(v)
    return b


def raw(b):
    return public.encode_public(b)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'watch.sqlite'
        self.store = Store(self.path)
        self.b = batch()
        self.wid = self.b['wallet_id']

    def tearDown(self):
        self.temp.cleanup()

    def test_import_idempotency_metadata_and_permissions(self):
        first = self.store.import_batch(raw(self.b), 'one')
        self.assertEqual(first['generation'], 1)
        self.assertEqual(first['vaults'][0]['address'][:3], 'bc1')
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        again = self.store.import_batch(raw(self.b), 'ignored')
        self.assertEqual(again, first)
        self.assertEqual(self.store.rename(self.wid, 'new')['label'], 'new')
        self.assertEqual(len(self.store.wallets()), 1)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
        reopened = Store(self.path)
        self.assertEqual(reopened.wallet(self.wid)['label'], 'new')

    def test_uint64_numeric_order_exhaustion_and_retry_after_reopen(self):
        b = batch((public.UINT64_MAX, 10, 2))
        self.store.import_batch(raw(b))
        responses = [self.store.allocate(self.wid, 'receive', f'r{i}') for i in range(3)]
        self.assertEqual([r['index'] for r in responses], ['2', '10', str(public.UINT64_MAX)])
        self.assertEqual(Store(self.path).allocate(self.wid, 'receive', 'r0'), responses[0])
        with self.assertRaises(ValueError): self.store.allocate(self.wid, 'receive', 'next')
        with self.assertRaises(ValueError): self.store.allocate(self.wid, 'change', 'r0')
        self.store.import_batch(raw(batch((1,), salt='a')))
        self.assertEqual(self.store.wallet(self.wid)['vaults'][0]['state'], 'quarantined')

    def test_concurrent_allocate_unique_and_same_request(self):
        self.store.import_batch(raw(batch(range(20))))
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda i: Store(self.path).allocate(self.wid, 'receive', f'r{i}'), range(20)))
        self.assertEqual(len({r['index'] for r in results}), 20)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            retries = list(pool.map(lambda _: self.store.allocate(self.wid, 'receive', 'r0'), range(16)))
        self.assertTrue(all(r == results[0] for r in retries))

    def test_import_collision_is_atomic_across_batches_wallets(self):
        self.store.import_batch(raw(self.b))
        conflicting = batch((3, 0), salt='other')
        with self.assertRaises(ValueError): self.store.import_batch(raw(conflicting))
        self.assertEqual(len(self.store.wallet(self.wid)['vaults']), 3)
        different = copy.deepcopy(self.b)
        different['account'] = '00' * 28 + '11111111'
        different['wallet_id'] = public.wallet_identity(different['network'], different['construction'], different['profile'], different['account'], different['wallet_tag'])
        with self.assertRaises(ValueError): self.store.import_batch(raw(different))
        self.assertEqual(len(self.store.wallets()), 1)
        # Identical coordinates through a differently shaped batch are idempotent.
        overlap = batch((2, 3))
        self.assertEqual(len(self.store.import_batch(raw(overlap))['vaults']), 4)

    def test_generation_cas_and_cache_exclusion(self):
        first = self.store.import_batch(raw(self.b))
        self.assertTrue(self.store.save_observation(self.wid, first['generation'], {'view': {'balance': 7}, 'checkpoints': ['abc']}))
        self.assertEqual(self.store.snapshot(self.wid)['observation']['view']['balance'], 7)
        same = self.store.import_batch(raw(self.b))
        self.assertIsNotNone(same['observation'])
        updated = self.store.import_batch(raw(batch((3,))))
        self.assertEqual(updated['generation'], first['generation'] + 1)
        self.assertIsNone(updated['observation'])
        self.assertFalse(self.store.save_observation(self.wid, first['generation'], {'view': {'balance': 999}}))
        self.assertTrue(self.store.save_observation(self.wid, updated['generation'], {'credential': 'internal-test-marker'}))
        self.assertNotIn(b'internal-test-marker', self.store.backup())
        self.store.clear_observation(self.wid)
        self.assertIsNone(self.store.wallet(self.wid)['observation'])

    def test_fresh_restore_blocks_existing_and_unseen_future_batches(self):
        self.store.import_batch(raw(self.b), 'backup')
        issued = self.store.allocate(self.wid, 'receive', 'r0')
        backup = self.store.backup()
        restored = Store(Path(self.temp.name) / 'restored.sqlite')
        self.assertEqual(restored.restore(backup)['wallets'], 1)
        self.assertTrue(restored.wallet(self.wid)['allocation_disabled'])
        self.assertEqual({v['state'] for v in restored.wallet(self.wid)['vaults']}, {'quarantined'})
        self.assertEqual(restored.allocate(self.wid, 'receive', 'r0'), issued)
        restored.import_batch(raw(batch((3, 4))))
        with self.assertRaises(ValueError): restored.allocate(self.wid, 'receive', 'new')
        new_account = batch((0,), account='00' * 28 + '22222222', salt='new-account')
        restored.import_batch(raw(new_account))
        self.assertEqual(restored.allocate(new_account['wallet_id'], 'receive', 'fresh')['index'], '0')

    def test_stale_merge_preserves_issued_highwater_and_isolates_other_wallets(self):
        self.store.import_batch(raw(self.b))
        stale = self.store.backup()
        self.store.allocate(self.wid, 'receive', 'r0')
        self.store.allocate(self.wid, 'receive', 'r1')
        self.store.restore(stale)
        self.assertEqual([v['state'] for v in self.store.wallet(self.wid)['vaults']], ['issued', 'issued', 'quarantined'])
        b = batch((8,), salt='tag-other'); b['wallet_tag'] = '33' * 32
        b['wallet_id'] = public.wallet_identity(b['network'], b['construction'], b['profile'], b['account'], b['wallet_tag'])
        self.assertFalse(self.store.import_batch(raw(b))['allocation_disabled'])
        self.assertEqual(self.store.allocate(b['wallet_id'], 'receive', 'independent')['index'], '8')
        saved = json.loads(self.store.backup())
        original = next(w for w in saved['wallets'] if w['wallet_id'] == self.wid)
        self.assertEqual(original['floors']['receive'], '2')

    def test_strict_backup_and_all_or_nothing_restore(self):
        self.store.import_batch(raw(self.b))
        before = self.store.backup()
        envelope = json.loads(before)
        self.assertEqual((envelope['format'], envelope['version']), ('pqsb-watch-backup', 1))
        for required in ('payments', 'fundings'):
            bad = json.loads(before); del bad['wallets'][0][required]
            with self.assertRaises(ValueError): self.store.restore(json.dumps(bad))
        for field in ('seed', 'credentials', 'observation', 'token'):
            bad = json.loads(before); bad[field] = 'forbidden'
            with self.assertRaises(ValueError): self.store.restore(json.dumps(bad))
        with self.assertRaises(ValueError): self.store.restore('{"version":1,"version":1}')
        bad = json.loads(before)
        bad['wallets'][0]['retired'] = [{'role': 'receive', 'index': '99'}]
        with self.assertRaises(ValueError): self.store.restore(json.dumps(bad))
        self.assertFalse(self.store.wallet(self.wid)['allocation_disabled'])
        self.assertEqual(self.store.backup(), before)
        bad = json.loads(before); bad['wallets'][0]['allocations'] = [{'role': 'receive', 'index': '0', 'request_id': 'same'}, {'role': 'receive', 'index': '1', 'request_id': 'same'}]
        with self.assertRaises(ValueError): self.store.restore(json.dumps(bad))
        self.assertEqual(self.store.backup(), before)

    def test_exception_mid_allocation_rolls_back_and_retry_is_exact(self):
        self.store.import_batch(raw(self.b))
        import qsb2.coldcard.store as module
        original = module._json
        def fail_response(value):
            if isinstance(value, dict) and value.get('request_id') == 'crash':
                raise RuntimeError('simulated interruption after state mutation')
            return original(value)
        with patch.object(module, '_json', side_effect=fail_response):
            with self.assertRaises(RuntimeError): self.store.allocate(self.wid, 'receive', 'crash')
        self.assertEqual(self.store.wallet(self.wid)['vaults'][0]['state'], 'available')
        response = self.store.allocate(self.wid, 'receive', 'crash')
        self.assertEqual(response['index'], '0')
        self.assertEqual(Store(self.path).allocate(self.wid, 'receive', 'crash'), response)

    def test_process_crash_before_commit_and_after_commit_before_delivery(self):
        self.store.import_batch(raw(self.b))
        before = """
import os,sys
from qsb2.coldcard import store
s=store.Store(sys.argv[1])
original=store._json
def crash(value):
    if isinstance(value,dict) and value.get('request_id')=='process-crash': os._exit(71)
    return original(value)
store._json=crash
s.allocate(sys.argv[2],'receive','process-crash')
"""
        run = subprocess.run([sys.executable, '-c', before, str(self.path), self.wid], capture_output=True)
        self.assertEqual(run.returncode, 71, run.stderr)
        self.assertEqual(Store(self.path).wallet(self.wid)['vaults'][0]['state'], 'available')
        after = """
import os,sys
from qsb2.coldcard.store import Store
Store(sys.argv[1]).allocate(sys.argv[2],'receive','process-crash')
os._exit(72)
"""
        run = subprocess.run([sys.executable, '-c', after, str(self.path), self.wid], capture_output=True)
        self.assertEqual(run.returncode, 72, run.stderr)
        recovered = Store(self.path).allocate(self.wid, 'receive', 'process-crash')
        self.assertEqual(recovered['index'], '0')
        self.assertEqual(Store(self.path).allocate(self.wid, 'receive', 'next')['index'], '1')

    def test_commit_failure_returns_no_result_and_rolls_back(self):
        self.store.import_batch(raw(self.b))
        connect = sqlite3.connect
        class FailingCommit:
            def __init__(self): self.db = connect(self.path, timeout=5, isolation_level=None)
            def __setattr__(self, name, value):
                if name == 'row_factory': self.db.row_factory = value
                else: object.__setattr__(self, name, value)
            def __getattr__(self, name): return getattr(self.db, name)
            def commit(self): raise sqlite3.OperationalError('disk full sensitive path')
        FailingCommit.path = self.path
        with patch('qsb2.coldcard.store.sqlite3.connect', side_effect=lambda *a, **k: FailingCommit()):
            with self.assertRaisesRegex(RuntimeError, '^watch storage unavailable; retry the same request$'):
                self.store.allocate(self.wid, 'receive', 'disk-full')
        self.assertEqual(self.store.allocate(self.wid, 'receive', 'disk-full')['index'], '0')

    def test_busy_database_returns_sanitized_error_without_allocation(self):
        self.store.import_batch(raw(self.b))
        with closing(sqlite3.connect(self.path, isolation_level=None)) as blocker:
            blocker.execute('BEGIN IMMEDIATE')
            with self.assertRaisesRegex(RuntimeError, '^watch storage unavailable; retry the same request$'):
                self.store.allocate(self.wid, 'receive', 'busy')
            blocker.rollback()
        self.assertEqual(self.store.allocate(self.wid, 'receive', 'busy')['index'], '0')


if __name__ == '__main__': unittest.main()
