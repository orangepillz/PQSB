"""WatchApp payment routes with PUBLIC F4 fixtures and real consensus validation.

Set PQSB_CONSENSUS_VERIFIER=/absolute/path/to/pinned/qsb_verify. Core is an
explicit response double: these tests make no mempool, mining, or chain claim.
"""
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from qsb2.coldcard import chain, payment, public
from qsb2.coldcard.store import Store
from qsb2.coldcard.web import WatchApp
from qsb2.tx import segwit_address
from browser_payment_server import PublicFixtureCore, CASES, HASHES


class RouteCore(chain.CoreRPC):
    """Exercise actual CoreRPC preflight/broadcast wrappers without network I/O."""
    def __init__(self):
        super().__init__('regtest', '/nonexistent/public-test-cookie')
        self.fixture=PublicFixtureCore()
        self.requests=[]
        self.offline=False
        self.allowed=True
        self.wrong_policy_id=False
        self.wrong_broadcast_id=False
        self.fail_method=None
    def _request(self, method, params):
        self.requests.append((method,params))
        if self.offline or method==self.fail_method:
            raise chain.CoreError('Explicit synthetic Core unavailable')
        if method=='testmempoolaccept':
            self.last_policy=bytes.fromhex(params[0][0])
            return [dict(allowed=self.allowed,txid='01'*32 if self.wrong_policy_id else payment.txid(self.last_policy),
                         **{'reject-reason':'' if self.allowed else 'synthetic-policy-rejection'})]
        if method=='sendrawtransaction':
            self.last_broadcast=bytes.fromhex(params[0])
            return '02'*32 if self.wrong_broadcast_id else payment.txid(self.last_broadcast)
        return self.fixture.call(method,*params)
    def submitted(self):return [entry for entry in self.requests if entry[0]=='sendrawtransaction']


class PaymentWebTests(unittest.TestCase):
    def setUp(self):
        verifier=os.environ.get('PQSB_CONSENSUS_VERIFIER')
        if not verifier:
            self.skipTest('Set PQSB_CONSENSUS_VERIFIER for actual consensus route integration')
        self.verifier=payment.ConsensusVerifier(verifier)
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.store=Store(Path(self.temp.name)/'watch.sqlite')
        for case in CASES:
            self.store.import_batch(public.encode_public(case['batch']),case['batch']['construction'])
            snapshot=self.store.snapshot(case['batch']['wallet_id'])
            raw=bytes.fromhex(case['funding']);tx=payment.parse_tx(raw);txid=payment.txid(raw)
            record=dict(txid=txid,inputs=[],outputs=[dict(value=n,script=s.hex()) for n,s in tx['outputs']],
                        coinbase=False,height=1,blockhash=HASHES[1],status='confirmed')
            observed=dict(checkpoints=HASHES.copy(),records={txid:record},status='current',checked_at=int(time.time()),tip_height=2)
            observed['view']=chain._view(observed,{v['script_pubkey']:(v['role'],v['index']) for v in snapshot['vaults']})
            self.assertTrue(self.store.save_observation(snapshot['wallet_id'],snapshot['generation'],observed))
        self.rpc=RouteCore();self.app=WatchApp(self.store,{'regtest':self.rpc},verifier=self.verifier)
        self.seg=next(c for c in CASES if c['batch']['construction']=='segwit-pins')
        self.legacy=next(c for c in CASES if c['batch']['construction']=='legacy')
        self.case=self.seg;self.ident='selected-public-request'

    def prepare(self,case=None,ident=None):
        self.case=case or self.seg;self.ident=ident or self.ident
        self.body=dict(wallet_id=self.case['batch']['wallet_id'],outpoint=payment.txid(bytes.fromhex(self.case['funding']))+':0',
                       recipient=segwit_address('regtest',0,b'\x22'*20),amount=89000,fee=1000,change=True,request_id=self.ident)
        result=self.app.route('/api/watch/payment/prepare',self.body)
        self.selected=dict(wallet_id=self.body['wallet_id'],request_id=self.ident,flow='payment')
        return result
    def route(self,action,**extra):return self.app.route('/api/watch/request/'+action,dict(self.selected,**extra))
    def accept(self):
        result=self.route('result',type='P',hex=self.case['signed_psbt'])
        self.assertTrue(result['verified']);self.assertEqual(result['state'],'authorized')
        self.assertEqual(self.route('export',type='T')['hex'],self.case['raw'])
        return result
    def assert_reserved(self):
        vaults=self.store.wallet(self.selected['wallet_id'])['vaults']
        states={(v['role'],v['index']):v['state'] for v in vaults}
        self.assertEqual(states[('receive','0')],'reserved')
        self.assertIn(states[('change','0')],('issued','quarantined'))
        self.assertNotIn('available',states.values())
        for role in ('receive','change'):
            with self.assertRaises(ValueError):self.store.allocate(self.selected['wallet_id'],role,'never-recycle-'+role)

    def test_selected_wallet_and_flow_are_checked_before_any_capability(self):
        self.prepare();self.accept();self.rpc.requests.clear()
        actions={'get':{},'psbt':{},'cancel':{},'result':{'type':'P','hex':self.case['signed_psbt']},
                 'export':{'type':'T'},'preflight':{},'broadcast':{},'reverify':{}}
        for action,extra in actions.items():
            with self.subTest(action=action):
                body=dict(self.selected,**extra);body['wallet_id']=self.legacy['batch']['wallet_id']
                with self.assertRaises(ValueError):self.app.route('/api/watch/request/'+action,body)
        with self.assertRaises(ValueError):self.route('get',flow='solver')
        with self.assertRaises(ValueError):self.route('get',private_key='not-a-supported-field')
        self.assertEqual(self.rpc.requests,[]);self.assertEqual(self.store.payment(self.ident)['state'],'authorized')

    def test_no_verifier_cannot_persist_or_export_an_incoming_result(self):
        self.prepare();self.app.verifier=None
        with self.assertRaises(ValueError):self.route('result',type='P',hex=self.case['signed_psbt'])
        with self.assertRaises(ValueError):self.route('export',type='P')
        with self.assertRaises(ValueError):self.route('export',type='T')
        with self.assertRaises(ValueError):self.route('preflight')
        with self.assertRaises(ValueError):self.route('broadcast')
        with sqlite3.connect(self.store.path) as db:
            self.assertEqual(db.execute('SELECT verified,result_raw,result_psbt FROM payments WHERE request=?',(self.ident,)).fetchone(),(0,None,None))
        self.assertEqual(self.rpc.submitted(),[]);self.assert_reserved()
        self.app.verifier=self.verifier;self.accept()

    def test_exact_prepare_retry_succeeds_with_core_unavailable(self):
        first=self.prepare();self.assertEqual(self.route('psbt')['hex'],self.case['original'])
        self.rpc.requests.clear();self.rpc.offline=True
        retried=self.app.route('/api/watch/payment/prepare',dict(self.body))
        self.assertEqual(retried['binding'],first['binding']);self.assertEqual(retried['request_id'],first['request_id'])
        self.assertEqual(self.route('psbt')['hex'],self.case['original'])
        for changed in ({'fee':1001},{'amount':88999},{'change':False},{'funding_hex':'00'}):
            with self.subTest(changed=changed),self.assertRaises(ValueError):self.app.route('/api/watch/payment/prepare',dict(self.body,**changed))
        self.assertEqual(self.rpc.requests,[]);self.assert_reserved()

    def test_preflight_never_submits_and_policy_rejection_does_not_release(self):
        self.prepare();result=self.accept();self.rpc.requests.clear()
        checked=self.route('preflight');self.assertTrue(checked['allowed']);self.assertEqual(checked['txid'],result['txid'])
        self.assertEqual(self.rpc.last_policy,bytes.fromhex(self.case['raw']));self.assertEqual(self.rpc.submitted(),[])
        self.rpc.allowed=False
        self.assertFalse(self.route('preflight')['allowed'])
        with self.assertRaises(ValueError):self.route('broadcast')
        self.assertEqual(self.rpc.submitted(),[]);self.assertEqual(self.store.payment(self.ident)['state'],'authorized');self.assert_reserved()

    def test_wrong_policy_transaction_id_is_not_reported_as_acceptance(self):
        self.prepare();self.accept();self.rpc.wrong_policy_id=True
        with self.assertRaises((ValueError,chain.CoreError)):self.route('preflight')
        with self.assertRaises((ValueError,chain.CoreError)):self.route('broadcast')
        self.assertEqual(self.rpc.submitted(),[]);self.assert_reserved()

    def test_broadcast_only_exact_verified_bytes_and_failures_keep_reservation(self):
        self.prepare();result=self.accept()
        self.rpc.fail_method='sendrawtransaction'
        with self.assertRaises(chain.CoreError):self.route('broadcast')
        self.assertEqual(self.store.payment(self.ident)['state'],'authorized')
        self.rpc.fail_method=None;self.rpc.wrong_broadcast_id=True
        with self.assertRaises(chain.CoreError):self.route('broadcast')
        self.assertEqual(self.store.payment(self.ident)['state'],'authorized')
        self.rpc.wrong_broadcast_id=False
        sent=self.route('broadcast');self.assertEqual(sent['state'],'broadcast');self.assertEqual(sent['txid'],result['txid'])
        self.assertEqual(self.rpc.last_broadcast,bytes.fromhex(self.case['raw']));self.assert_reserved()

    def test_legacy_result_can_be_exported_but_not_automatically_broadcast(self):
        self.prepare(self.legacy);self.accept();self.rpc.requests.clear()
        self.assertTrue(self.route('preflight')['allowed'])
        with self.assertRaisesRegex(ValueError,'Legacy'):self.route('broadcast')
        self.assertEqual(self.rpc.submitted(),[]);self.assert_reserved()

    def test_restored_public_result_requires_real_reverification(self):
        self.prepare();self.accept();backup=self.store.backup()
        restored=Store(Path(self.temp.name)/'restored.sqlite');restored.restore(backup)
        self.store=restored;self.app=WatchApp(restored,{'regtest':self.rpc},verifier=None)
        record=self.route('get');self.assertFalse(record['verified']);self.assertTrue(record['verification_required'])
        for action,extra in [('export',{'type':'P'}),('export',{'type':'T'}),('reverify',{}),('preflight',{}),('broadcast',{})]:
            with self.subTest(action=action),self.assertRaises(ValueError):self.route(action,**extra)
        self.assertTrue(restored.wallet(self.selected['wallet_id'])['allocation_disabled'])
        self.app.verifier=self.verifier
        self.assertTrue(self.route('reverify')['verified']);self.assertEqual(self.route('export',type='T')['hex'],self.case['raw'])
        self.assert_reserved()

    def test_external_funding_sync_tracks_each_ordinary_input_conflict(self):
        # Explicitly compromised ordinary key 7 exists ONLY in this test fixture.
        # The actual watch route never calls a signer or obtains this key.
        from qsb2 import ecc
        from qsb2.script import hash160,push
        from qsb2.tx import Tx,Input
        from qsb2.coldcard.psbt import PSBT
        key=7;pub=ecc.compress(ecc.mul(key));source=b'\x76\xa9\x14'+hash160(pub)+b'\x88\xac'
        previous=[]
        for n,value in enumerate((200000,150000)):
            previous.append(payment.serialize_tx(dict(version=2,locktime=n,
                inputs=[dict(prevout=b'\x11'*32+bytes(4),script_sig=b'',witness=[],sequence=0xffffffff)],
                outputs=[(value,source)])))
        inputs=[dict(prevout=payment.dsha(raw)+bytes(4),script_sig=b'',witness=[],sequence=0xffffffff) for raw in previous]
        template=PSBT({b'\0':payment.serialize_tx(dict(version=2,locktime=0,inputs=inputs,outputs=[(349000,b'\x51')]))},
                      [{b'\0':raw} for raw in previous],[{}]).serialize()
        from test_payment import ALL
        fresh=next(b for b in ALL if b['network']=='regtest' and b['construction']=='legacy' and b['profile']==100)
        self.store.import_batch(public.encode_public(fresh))
        wid=fresh['wallet_id']
        body=dict(wallet_id=wid,role='receive',index='0',template_hex=template.hex(),previous_hex=[],amount=100000,
                  fee=1000,external_change_address=segwit_address('regtest',0,b'\x22'*20),request_id='ordinary-external')
        self.app.route('/api/watch/funding/prepare',body)
        self.selected=dict(wallet_id=wid,request_id=body['request_id'],flow='funding')
        original=bytes.fromhex(self.route('psbt')['hex']);psbt=PSBT.parse(original);tx=payment.parse_tx(psbt.global_map[b'\0'])
        oracle=Tx(tx['version'],tx['locktime']);oracle.outputs=tx['outputs']
        oracle.inputs=[Input(item['prevout'][:32][::-1].hex(),0,item['sequence']) for item in tx['inputs']]
        for i in range(2):psbt.inputs[i][b'\x07']=push(ecc.der(*ecc.sign(key,oracle.legacy_digest(i,source))))+push(pub)
        authorized=self.route('result',type='P',hex=psbt.serialize().hex());self.assertTrue(authorized['verified'])
        exact=self.route('export',type='T')['hex']
        points={payment.txid(raw)+':0' for raw in previous}
        self.assertEqual(self.app.funding_outpoints(body['request_id']),points)
        for point in points:
            self.app.sync_requests(wid,dict(status='current',records={'77'*32:dict(txid='77'*32,status='confirmed',blockhash='88'*32,inputs=[point])}))
            self.assertEqual(self.store.funding(body['request_id'])['state'],'conflicted')
            self.assertEqual(self.route('export',type='T')['hex'],exact)
            self.app.sync_requests(wid,dict(status='current',records={}))
            self.assertEqual(self.store.funding(body['request_id'])['state'],'authorized')
        self.app.sync_requests(wid,dict(status='current',records={authorized['txid']:dict(txid=authorized['txid'],status='confirmed',blockhash='99'*32,inputs=list(points))}))
        self.assertEqual(self.store.funding(body['request_id'])['state'],'confirmed')
        with self.assertRaises(ValueError):self.app.route('/api/watch/funding/prepare',dict(body,request_id='never-reuse'))
        with self.assertRaises(ValueError):self.route('broadcast')
        self.assertEqual(self.rpc.submitted(),[])

    def test_confirmation_reorg_conflict_never_release_authorized_vaults(self):
        self.prepare();result=self.accept();wid=self.selected['wallet_id'];txid=result['txid'];point=self.body['outpoint']
        def sync(records,status='current'):
            self.app.sync_requests(wid,{'status':status,'records':records})
            self.assert_reserved();self.assertEqual(self.route('export',type='T')['hex'],self.case['raw'])
        sync({txid:dict(txid=txid,status='confirmed',blockhash='44'*32,inputs=[point])})
        self.assertEqual(self.store.payment(self.ident)['state'],'confirmed')
        sync({},status='unavailable');self.assertEqual(self.store.payment(self.ident)['state'],'confirmed')
        sync({txid:dict(txid=txid,status='orphaned',blockhash=None,inputs=[point])})
        self.assertEqual(self.store.payment(self.ident)['state'],'authorized')
        sync({'55'*32:dict(txid='55'*32,status='confirmed',blockhash='66'*32,inputs=[point])})
        self.assertEqual(self.store.payment(self.ident)['state'],'conflicted')
        sync({txid:dict(txid=txid,status='pending',blockhash=None,inputs=[point])})
        self.assertEqual(self.store.payment(self.ident)['state'],'broadcast')
        sync({});self.assertEqual(self.store.payment(self.ident)['state'],'authorized')

if __name__=='__main__':unittest.main()
