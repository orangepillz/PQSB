"""v2 PUBLIC compromised fixtures; discovery is never signing authorization."""
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parents[1]));sys.path.insert(0,str(HERE))
from qsb2.coldcard import discovery as D, public as P, payment as Pay
from qsb2.coldcard.psbt import PSBT,proprietary
from qsb2.coldcard.store import Store
from qsb2.coldcard.web import WatchApp
from qsb2.tx import segwit_address
from derivation_oracle import Coordinates,derive,wallet_tag
from vectors import bip39_seed,generate,reference_lock
V1=json.loads((HERE/'public-v1-vectors.json').read_text())
V2=json.loads((HERE/'public-v2-vectors.json').read_text())


def funding(batch):
    code=bytes.fromhex(P.reconstruct_public(batch)[0]['script_pubkey'])
    return Pay.serialize_tx(dict(version=2,locktime=0,inputs=[dict(prevout=b'\x11'*32+bytes(4),script_sig=b'',witness=[],sequence=0xffffffff)],outputs=[(100000,code)]))


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=Store(Path(self.tmp.name)/'watch.sqlite')
        self.batch=next(copy.deepcopy(b) for b in V2 if b['network']=='regtest' and b['construction']=='segwit-pins')
    def test_26_v2_vectors_and_v1_byte_compatibility(self):
        for version in (1,2):
            self.assertEqual(generate(version),json.loads((HERE/f'derivation-v{version}-vectors.json').read_text()))
        for b in V1+V2:
            with patch('qsb2.p2wsh_pins.PinLock.__init__',side_effect=AssertionError('secret constructor')),patch('qsb2.legacy_four.Lock.__init__',side_effect=AssertionError('secret constructor')):
                self.assertEqual(P.parse_public(P.encode_public(b)),b)
                self.assertTrue(P.reconstruct_public(b)[0]['script'])
        old=json.loads((HERE/'derivation-v1-vectors.json').read_text())
        new=json.loads((HERE/'derivation-v2-vectors.json').read_text())
        for before,after in zip(old['vectors'],new['vectors']):self.assertNotEqual(before['script_hex'],after['script_hex'])
    def test_v2_public_fixture_exact_reference(self):
        secret=json.loads((HERE/'derivation-v2-vectors.json').read_text())
        for batch,item in zip(V2,secret['vectors']):
            self.assertEqual(P.reconstruct_public(batch)[0]['script'],item['script_hex'])
            self.assertEqual(batch['wallet_tag'],item['wallet_tag'])
    def test_version_account_and_root_separation(self):
        seed=bip39_seed();a=Coordinates('regtest','segwit-pins',64,bytes(32),'receive',0,2)
        self.assertNotEqual(wallet_tag(seed,a),wallet_tag(bip39_seed(passphrase='wrong'),a))
        for changed in (Coordinates('main','segwit-pins',64,bytes(32),'receive',0,2),Coordinates('regtest','segwit-pins',64,bytes(31)+b'\1','receive',0,2)):
            self.assertNotEqual(wallet_tag(seed,a),wallet_tag(seed,changed))
        bad=copy.deepcopy(self.batch);bad['account']='01'+'00'*31
        with self.assertRaises(ValueError):P.validate_public(bad)
        bad=copy.deepcopy(self.batch);bad['version']=1
        with self.assertRaises(ValueError):P.validate_public(bad)
        with self.assertRaises(ValueError):Coordinates('regtest','segwit-pins',64,b'\1'+bytes(31),'receive',0,2).encode()
    def test_strict_request_and_full_plan(self):
        plan=D.plan('regtest','0',8,'0',16)
        self.assertEqual(len(plan),208);self.assertEqual(sum(r['count'] for r in plan),3328)
        self.assertEqual({r['role'] for r in plan},{'receive','change'})
        for r in plan:self.assertEqual(D.parse_request(D.encode_request(r)),r)
        for key,value in [('account_index','01'),('start','-1'),('count',True),('count',65),('version',1),('extra',0),('account_index',str(1<<32)),('start',str(1<<64))]:
            r=dict(plan[0]);r[key]=value
            with self.assertRaises(ValueError):D.validate_request(r)
        r=dict(plan[0],start=str((1<<64)-1),count=2)
        with self.assertRaises(ValueError):D.validate_request(r)
        with self.assertRaises(ValueError):D.parse_request(b'{"version":2,"version":2}')
        with self.assertRaises(ValueError):D.parse_request(b' '*2049)
        self.assertEqual(D.plan('main','32',1,'4096',64)[0]['account_index'],'32')
    def test_import_is_quarantined_and_coverage_exact(self):
        wallet=self.store.import_batch(P.encode_public(self.batch))
        self.assertTrue(wallet['discovery_only']);self.assertTrue(wallet['allocation_disabled'])
        self.assertEqual(wallet['vaults'][0]['state'],'quarantined')
        self.assertEqual(wallet['discovery']['ranges'],{'receive':[['0','0']],'change':[]})
        self.assertFalse(wallet['discovery']['complete_history'])
        with self.assertRaises(ValueError):self.store.allocate(wallet['wallet_id'],'receive','no-authority')
        reopened=Store(self.store.path).wallet(wallet['wallet_id'])
        self.assertEqual(reopened['discovery'],wallet['discovery'])
    def make_v2(self, seed, role='receive', index=0, purpose='discovery'):
        coord=Coordinates('regtest','segwit-pins',64,bytes(32),role,index,2)
        lock=reference_lock(derive(seed,coord))
        return P.make_public_batch(network='regtest',construction='segwit-pins',profile=64,account=bytes(32).hex(),
            wallet_tag=wallet_tag(seed,coord).hex(),version=2,purpose=purpose,
            vaults=[dict(role=role,index=str(index),cosigner=lock.pub.hex(),
                        scalar_commitments=[[x.hex() for x in lock.coms]],auxiliary_commitments=[])])

    def test_purpose_workflow_and_wallet_scoped_permanent_quarantine(self):
        first=dict(self.batch,purpose='allocated')
        second=self.make_v2(bip39_seed(passphrase='unrelated public fixture'),purpose='allocated')
        a=self.store.import_batch(P.encode_public(first));b=self.store.import_batch(P.encode_public(second))
        self.assertFalse(a['allocation_disabled']);self.assertFalse(b['allocation_disabled'])
        self.assertEqual(first['account'],second['account']);self.assertNotEqual(a['wallet_id'],b['wallet_id'])
        recovered=self.store.import_batch(P.encode_public(self.batch))
        self.assertTrue(recovered['allocation_disabled'])
        self.assertTrue(self.store.import_batch(P.encode_public(first))['allocation_disabled'])
        with self.assertRaises(ValueError):self.store.allocate(a['wallet_id'],'receive','first-blocked')
        self.assertEqual(self.store.allocate(b['wallet_id'],'receive','second-independent')['index'],'0')
        backup=json.loads(self.store.backup())
        records=next(w for w in backup['wallets'] if w['wallet_id']==a['wallet_id'])
        self.assertEqual({v['purpose'] for v in records['batches']},{'allocated','discovery'})
        restored=Store(Path(self.tmp.name)/'purpose-restore.sqlite');restored.restore(json.dumps(backup))
        self.assertTrue(all(w['allocation_disabled'] for w in restored.wallets()))
        recovery=Store(Path(self.tmp.name)/'explicit-recovery.sqlite')
        app=WatchApp(recovery,{})
        value=app.route('/api/watch/discovery/import',dict(batch=P.encode_public(second).decode(),label='Recovery'))
        self.assertTrue(value['allocation_disabled'])
        bulk=Store(Path(self.tmp.name)/'bulk-recovery.sqlite')
        D.import_stream(bulk,io.BytesIO(P.encode_public(first)+b'\n'))
        self.assertTrue(bulk.wallet(first['wallet_id'])['allocation_disabled'])

    def test_allocated_v2_can_prepare_finite_fresh_change_but_purpose_is_not_identity(self):
        first=dict(self.batch,purpose='allocated');change=self.make_v2(bip39_seed(),'change',purpose='allocated')
        self.store.import_batch(P.encode_public(first));self.store.import_batch(P.encode_public(change))
        wid=first['wallet_id'];self.assertEqual(change['wallet_id'],wid)
        self.assertEqual(P.reconstruct_public(first),P.reconstruct_public(self.batch))
        result=self.store.prepare_payment(wid,'receive','0',funding_tx=funding(first),vout=0,
            recipient=segwit_address('regtest',0,b'\x22'*20),amount=89000,fee=1000,request_id='new-wallet')
        self.assertEqual(result['change']['index'],'0')
        request=Pay.inspect_request(self.store.payment_request('new-wallet'),self.store.wallet(wid))
        self.assertEqual(request['change'][:2],b'\0\2')
        for purpose in ('unknown',None,True):
            bad=dict(first,purpose=purpose)
            with self.assertRaises(ValueError):P.validate_public(bad)
        with self.assertRaises(ValueError):P.validate_public(dict(V1[0],purpose='allocated'))

    def test_v2_quarantine_does_not_reinterpret_v1_account_domain(self):
        old=copy.deepcopy(V1[0]);old['account']='00'*32
        old['wallet_id']=P.wallet_identity(old['network'],old['construction'],old['profile'],old['account'],old['wallet_tag'])
        self.store.import_batch(P.encode_public(old))
        self.store.import_batch(P.encode_public(self.batch))
        self.assertFalse(self.store.wallet(old['wallet_id'])['allocation_disabled'])
        self.assertEqual(self.store.allocate(old['wallet_id'],'receive','v1-independent')['index'],'0')

    def test_sparse_later_indexes_change_and_multiple_accounts(self):
        seed=bip39_seed();wallets={}
        for account,role,index in ((0,'receive',0),(0,'receive',7),(0,'change',3),(3,'receive',15)):
            account32=bytes(28)+account.to_bytes(4,'big')
            coord=Coordinates('regtest','segwit-pins',64,account32,role,index,2)
            lock=reference_lock(derive(seed,coord))
            vault=dict(role=role,index=str(index),cosigner=lock.pub.hex(),
                scalar_commitments=[[x.hex() for x in lock.coms]],auxiliary_commitments=[])
            batch=P.make_public_batch(network='regtest',construction='segwit-pins',profile=64,account=account32.hex(),
                wallet_tag=wallet_tag(seed,coord).hex(),vaults=[vault],version=2)
            wallets[account]=self.store.import_batch(P.encode_public(batch))['wallet_id']
        detail=self.store.wallet(wallets[0])
        self.assertEqual(detail['discovery']['ranges'],{'receive':[['0','0'],['7','7']],'change':[['3','3']]})
        self.assertEqual(self.store.wallet(wallets[3])['discovery']['ranges']['receive'],[['15','15']])
        for wid in wallets.values():
            with self.assertRaises(ValueError):self.store.allocate(wid,'receive','cannot-infer-unused-'+wid)
        restored=Store(Path(self.tmp.name)/'restored.sqlite');restored.restore(self.store.backup())
        self.assertEqual(restored.wallet(wallets[0])['discovery']['ranges'],detail['discovery']['ranges'])
        self.assertTrue(restored.wallet(wallets[0])['allocation_disabled'])

    def test_stream_bounded_idempotent_partial_failure(self):
        raw=P.encode_public(self.batch)
        class Bounded(io.BytesIO):
            def read(self,*a):raise AssertionError('whole-file read')
            def readline(self,n=-1):
                self.assert_bound(n);return super().readline(n)
            @staticmethod
            def assert_bound(n):assert 0<n<=P.MAX_BYTES+2
        result=D.import_stream(self.store,Bounded(raw+b'\n'+raw+b'\n'))
        self.assertEqual(result['batches'],2)
        self.assertEqual(self.store.wallet(self.batch['wallet_id'])['generation'],1)
        with self.assertRaises(ValueError):D.import_stream(self.store,Bounded(raw+b'\nnot-json\n'))
        self.assertEqual(len(self.store.wallet(self.batch['wallet_id'])['vaults']),1)
        with self.assertRaises(ValueError):D.import_stream(self.store,Bounded(b'A'*(P.MAX_BYTES+2)))
    def test_v2_sweep_psbt_and_no_ambiguous_change(self):
        for batch in V2:
            self.store.import_batch(P.encode_public(batch))
            wid=batch['wallet_id'];raw=funding(batch);recipient=segwit_address(batch['network'],0,b'\x22'*20)
            with self.assertRaises(ValueError):self.store.prepare_payment(wid,'receive','0',funding_tx=raw,vout=0,recipient=recipient,amount=89000,fee=1000,request_id='change-'+wid)
            result=self.store.prepare_payment(wid,'receive','0',funding_tx=raw,vout=0,recipient=recipient,amount=99000,fee=1000,request_id='sweep-'+wid,change=False)
            request=self.store.payment_request(result['request_id']);checked=Pay.inspect_request(request,self.store.wallet(wid))
            self.assertEqual(checked['coordinates'][:2],b'\0\2');self.assertIsNone(checked['change'])
            p=PSBT.parse(request);p.global_map[proprietary(1)]=b'\0\1';p.global_map[proprietary(2)]=Pay.binding(p)
            with self.assertRaises(ValueError):Pay.inspect_request(p.serialize())
            with self.assertRaises(ValueError):self.store.allocate(wid,'change','untrusted-'+wid)
    def test_coverage_and_wallet_view_share_effective_freshness(self):
        from qsb2.coldcard.web import self_summaries
        detail=self.store.import_batch(P.encode_public(self.batch));wid=detail['wallet_id']
        view=dict(status='current',complete_history=True,provisional=False,available=100000,
            checked_at=879,scanned_height=2,tip_height=2)
        self.store.save_observation(wid,detail['generation'],{'view':view,'records':{}})
        app=WatchApp(self.store,{})
        for now,status,complete in ((999,'current',True),(1000,'stale',False)):
            with patch('time.time',return_value=now):
                stored=self.store.wallet(wid)
                self.assertEqual(stored['discovery']['chain_status'],status)
                self.assertEqual(stored['discovery']['complete_history'],complete)
                for visible in (app.detail(wid),self_summaries(app)[0]):
                    self.assertEqual(visible['observation']['status'],status)
                    self.assertEqual(visible['discovery']['chain_status'],status)
                    self.assertEqual(visible['observation']['complete_history'],complete)
                    self.assertEqual(visible['discovery']['complete_history'],complete)
                    if not complete:self.assertEqual(visible['observation']['available'],0)
        # Cached historical data remains intact for scanner revalidation.
        self.assertEqual(self.store.snapshot(wid)['observation']['view'],view)

    def test_public_routes(self):
        app=WatchApp(self.store,{})
        result=app.route('/api/watch/discovery/plan',dict(network='regtest',account_start='0',account_count=1,start='0',count=4))
        self.assertEqual(len(result['requests']),26)
        encoded=app.route('/api/watch/discovery/request',dict(request=result['requests'][0]))
        self.assertEqual(D.parse_request(bytes.fromhex(encoded['hex'])),result['requests'][0])
        detail=app.route('/api/watch/discovery/import',dict(batch=P.encode_public(self.batch).decode(),label='Recovered'))
        self.assertTrue(detail['allocation_disabled'])
        with self.assertRaises(ValueError):app.route('/api/watch/discovery/import',dict(batch=P.encode_public(V1[0]).decode(),label='old'))

if __name__=='__main__':unittest.main()
