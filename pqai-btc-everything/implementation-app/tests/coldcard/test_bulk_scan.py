import argparse
import copy
import importlib.util
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
import unittest

app = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(app));sys.path.insert(0,str(app/'tests/coldcard'))
from test_chain import FakeCore, transaction, hashed
from qsb2.coldcard.chain import scan
from qsb2.coldcard import bulk_scan as bulk


def script(n): return '0020' + hashed(n)


class Store:
    """Explicit generation-CAS model; no authority or secret state."""
    def __init__(self, count=2, vaults=1):
        self.data = {str(i): dict(wallet_id=str(i), network='regtest', generation=1,
            vaults=[dict(script_pubkey=script(i*32+j+1), role='receive' if j<16 else 'change',
                         index=str(j%16)) for j in range(vaults)], observation=None) for i in range(count)}
    def snapshot(self, w): return copy.deepcopy(self.data[w])
    def save_observation(self, w, generation, state):
        if self.data[w]['generation'] != generation: return False
        self.data[w]['observation'] = copy.deepcopy(state); return True


class Tests(unittest.TestCase):
    def setUp(self):
        self.core = FakeCore(); self.core.network = 'regtest'; self.store = Store()
    def run_batch(self, **kwargs): return bulk.scan_batch(self.store,list(self.store.data),self.core,**kwargs)
    def test_one_body_fetch_isolation_exact_single_scanner_parity(self):
        self.core.block([transaction(10, [(100,script(1)), (200,script(33))])])
        self.core.block([transaction(11,[(90,'51')],[(10,0)])])
        self.core.pool[hashed(12)] = transaction(12,[(50,script(33))])
        before = [self.store.snapshot(w) for w in self.store.data]
        result = self.run_batch()
        self.assertTrue(result['complete']); self.assertEqual(result['body_fetches'],4)
        self.assertEqual(self.core.calls.count('getblock'),3)
        self.assertEqual(self.core.calls.count('getrawtransaction'),1)
        for w,snapshot in zip(self.store.data,before):
            expected = scan(snapshot,self.core)
            actual = self.store.snapshot(w)['observation']
            actual.pop('checked_at'); expected.pop('checked_at')
            actual['view'].pop('checked_at');expected['view'].pop('checked_at')
            self.assertEqual(actual,expected)
        a=self.store.snapshot('0')['observation']['view'];b=self.store.snapshot('1')['observation']['view']
        self.assertEqual((a['confirmed'],b['confirmed'],b['pending']),(0,200,50))
        self.assertNotIn(hashed(11),[r['txid'] for r in b['history']])
    def test_3328_vaults_and_104_wallets_fetch_each_block_once(self):
        self.store=Store(104,32)
        for n in range(1,5):self.core.block([transaction(100+n,[(n,script(n))])])
        result=self.run_batch()
        self.assertTrue(result['complete']);self.assertEqual(result['body_fetches'],5)
        self.assertEqual(self.core.calls.count('getblock'),5)
        self.assertEqual(result['body_cache_hits'],5*103)
    def test_cancel_persist_restart_and_generation_race(self):
        self.core.block([transaction(10,[(100,script(1))])])
        stopped=[False]
        result=self.run_batch(cancel=lambda:stopped[0],progress=lambda event:stopped.__setitem__(0,True))
        self.assertTrue(result['canceled']);self.assertFalse(result['complete'])
        self.assertIsNotNone(self.store.snapshot('0')['observation'])
        self.assertIsNone(self.store.snapshot('1')['observation'])
        for _ in range(3):
            if self.run_batch()['complete']:break
        else:self.fail('restart did not catch up')
        def race(event):
            if event['completed_wallets']==2:self.store.data['0']['generation']+=1
        result=self.run_batch(progress=race)
        self.assertFalse(result['complete']);self.assertEqual(result['changed_generations'],['0'])
    def test_chunk_resume_and_pruned_provisional(self):
        self.core.block([transaction(10,[(100,script(1))])])
        self.assertFalse(self.run_batch(max_blocks=1)['complete'])
        self.assertTrue(self.run_batch(max_blocks=1)['complete'])
        self.store=Store();self.core.pruneheight=2
        result=self.run_batch();self.assertFalse(result['complete'])
        self.assertEqual(self.store.snapshot('0')['observation']['view']['available'],0)
    def test_reorg_mempool_failure_and_tracked_external_input(self):
        self.core.block([transaction(10,[(100,script(1))])]);self.run_batch()
        self.core.pool[hashed(20)]=transaction(20,[(90,'51')],[(99,0)])
        track=lambda snap:[hashed(99)+':0'] if snap['wallet_id']=='1' else []
        self.run_batch(tracked_outpoints=track)
        self.assertTrue(self.run_batch(tracked_outpoints=track)['complete'])
        b=self.store.snapshot('1')['observation']['view']
        self.assertEqual(b['confirmed'],0);self.assertEqual([r['txid'] for r in b['history']],[hashed(20)])
        self.core.fail='getrawmempool';self.assertFalse(self.run_batch(tracked_outpoints=track)['complete'])
        self.assertEqual(self.store.snapshot('1')['observation']['records'][hashed(20)]['status'],'pending')
        self.core.fail=None;self.core.blocks.pop();self.core.pool={};self.core.block(identity=777)
        self.assertTrue(self.run_batch(tracked_outpoints=track)['complete'])
        self.assertEqual(self.store.snapshot('0')['observation']['view']['confirmed'],0)
        self.assertEqual(self.store.snapshot('0')['observation']['records'][hashed(10)]['status'],'orphaned')
    def test_earlier_wallet_freshness_and_midbatch_reorg(self):
        self.core.block([transaction(10,[(100,script(1))])])
        clock=[1000]
        def expire(event):
            if event['completed_wallets']==1:clock[0]+=121
        with patch('time.time',side_effect=lambda:clock[0]):
            self.assertFalse(self.run_batch(progress=expire)['complete'])
        def reorg(event):
            if event['completed_wallets']==1:
                self.core.blocks.pop();self.core.block(identity=999)
        self.assertFalse(self.run_batch(progress=reorg)['complete'])
        self.assertTrue(self.run_batch()['complete'])
    def test_lagging_wallets_finish_with_one_body_rounds(self):
        for _ in range(9):self.core.block()
        self.store.data['0']['observation']=scan(self.store.snapshot('0'),self.core,max_blocks=5)
        rounds=0
        while rounds<20:
            result=self.run_batch(cache_budget=bulk.MAX_ITEM_BYTES)
            rounds+=1
            if result['complete']:break
        self.assertTrue(result['complete']);self.assertLessEqual(rounds,11)
        self.assertTrue(all(len(s['observation']['checkpoints'])==10 for s in self.store.data.values()))
    def test_cache_limit_clear_failure_and_no_silent_refetch(self):
        self.core.block()
        with patch.object(bulk, 'MAX_ITEM_BYTES', 1):
            result=self.run_batch(cache_budget=1)
        self.assertFalse(result['complete'])
        self.assertTrue(all(v['status']=='unavailable' for v in result['wallets'].values()))
        self.assertIn('cache limit',self.store.snapshot('0')['observation']['error'])
        self.assertEqual(self.core.calls.count('getblock'),1)
        self.assertTrue(self.run_batch()['complete'])
    def test_real_store_generation_cas_and_restart(self):
        import json
        from qsb2.coldcard.store import Store as SQLiteStore
        fixture=next(v for v in json.loads((app/'tests/coldcard/public-v1-vectors.json').read_text())
                     if v['network']=='regtest' and v['construction']=='segwit-pins' and v['profile']==64)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'watch.sqlite';store=SQLiteStore(path)
            wallet=store.import_batch(json.dumps(fixture),'PUBLIC TEST')
            wid=wallet['wallet_id'];self.core.block()
            first=bulk.scan_batch(store,[wid],self.core,max_blocks=1)
            self.assertFalse(first['complete'])
            store=SQLiteStore(path)
            self.assertTrue(bulk.scan_batch(store,[wid],self.core)['complete'])
            def invalidate(event):store.clear_observation(wid)
            result=bulk.scan_batch(store,[wid],self.core,progress=invalidate)
            self.assertFalse(result['complete']);self.assertEqual(result['changed_generations'],[wid])
    def test_limits_and_mixed_network(self):
        for ids in ([],['0','0'],['0']*105):
            with self.assertRaises(ValueError):bulk.scan_batch(self.store,ids,self.core)
        self.store.data['1']['network']='main'
        with self.assertRaises(ValueError):self.run_batch()
    def test_cancel_inside_rpc_keeps_partial_observation(self):
        count=[0]
        def cancel():count[0]+=1;return count[0]>5
        self.core.block();result=self.run_batch(cancel=cancel)
        self.assertFalse(result['complete']);self.assertTrue(result['canceled'])
        self.assertEqual(self.store.snapshot('0')['observation']['status'],'unavailable')

if __name__=='__main__': unittest.main()
