"""Payment-specific Core boundaries using explicit read/write RPC models."""
import copy
from decimal import Decimal
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from qsb2.coldcard import chain
from qsb2.coldcard.payment import parse_transaction

FIXTURE=json.loads(Path(__file__).with_name('device-payment-v1.json').read_text())['cases'][0]
FUNDING=bytes.fromhex(FIXTURE['funding'])
RAW=bytes.fromhex(FIXTURE['raw'])
TXID=parse_transaction(FUNDING)['txid']
FINAL_ID=parse_transaction(RAW)['txid']
SCRIPT=parse_transaction(FUNDING)['outputs'][0][1].hex()
POINT=TXID+':0'

def hashed(n): return f'{n:064x}'


def snapshot():
    coin=dict(outpoint=POINT,role='receive',index='0',status='confirmed',mature=True,pending_spenders=[],
              value=100000,confirmations=111,blockhash=hashed(10))
    return dict(network='regtest',vaults=[dict(role='receive',index='0',script_pubkey=SCRIPT)],
                observation=dict(checkpoints=[chain.GENESIS['regtest']]+[hashed(i) for i in range(1,121)],
                  view=dict(status='current',provisional=False,complete_history=True,checked_at=1000,utxos=[coin])))


class Core:
    network='regtest'
    def __init__(self):
        self.calls=[]
        self.info=dict(chain='regtest',blocks=120,headers=120,initialblockdownload=False,bestblockhash=hashed(120))
        self.genesis=chain.GENESIS['regtest'];self.tip=hashed(120)
        self.utxo=dict(bestblock=hashed(120),value=Decimal('0.001'),scriptPubKey={'hex':SCRIPT},confirmations=111,coinbase=False)
        self.raw=FUNDING.hex();self.fail=None;self.after_raw=None
    def call(self,method,*args):
        self.calls.append((method,args))
        if method==self.fail:raise chain.CoreError('simulated unavailable')
        if method=='getblockchaininfo':return copy.deepcopy(self.info)
        if method=='getblockhash':return self.genesis if args==(0,) else self.tip
        if method=='gettxout':return copy.deepcopy(self.utxo)
        if method=='getrawtransaction':
            if self.after_raw:self.after_raw(self)
            return self.raw
        raise AssertionError('unexpected capability '+method)


class PaymentChainTests(unittest.TestCase):
    def setUp(self):
        self.clock=patch.object(chain.time,'time',return_value=1005);self.clock.start();self.addCleanup(self.clock.stop)
        self.core=Core();self.snapshot=snapshot()
    def select(self,supplied=None):return chain.payment_input(self.snapshot,self.core,POINT,supplied)

    def test_fresh_identity_tip_utxo_and_full_funding_fetch(self):
        before=copy.deepcopy(self.snapshot)
        coin,raw,index=self.select()
        self.assertEqual((raw,index),(FUNDING,0));self.assertEqual(coin['outpoint'],POINT)
        self.assertIn(('gettxout',(TXID,0,True)),self.core.calls)
        self.assertIn(('getrawtransaction',(TXID,False,hashed(10))),self.core.calls)
        self.assertEqual(sum(m=='getblockchaininfo' for m,_ in self.core.calls),2)
        self.assertEqual(self.snapshot,before)
        coin['value']=0;self.assertEqual(self.snapshot,before)

    def test_observation_age_completeness_and_mempool_fail_closed(self):
        for field,value in [('checked_at',884),('checked_at',1006),('checked_at',True),('status','unavailable'),
                            ('provisional',True),('complete_history',False)]:
            with self.subTest(field=field):
                self.snapshot=snapshot();self.snapshot['observation']['view'][field]=value
                self.core.calls=[]
                with self.assertRaises(chain.CoreError):self.select()
                self.assertEqual(self.core.calls,[])
        for field,value in [('status','pending'),('mature',False),('pending_spenders',['a'*64])]:
            self.snapshot=snapshot();self.snapshot['observation']['view']['utxos'][0][field]=value
            with self.assertRaises(chain.CoreError):self.select()
        self.snapshot=snapshot();self.snapshot['observation']['view']['utxos']*=2
        with self.assertRaises(chain.CoreError):self.select()

    def test_wrong_identity_sync_and_stale_tip(self):
        for target,field,value in [('info','chain','main'),('info','initialblockdownload',True),('info','headers',121),
                                   ('info','blocks',True),('info','headers',True),('info','bestblockhash','bad'),
                                   ('core','genesis','0'*64),('core','tip','f'*64),('core','network','main')]:
            self.core=Core()
            if target=='info':self.core.info[field]=value
            else:setattr(self.core,field,value)
            with self.subTest(field=field),self.assertRaises(chain.CoreError):self.select()
            self.assertFalse(any(m=='gettxout' for m,_ in self.core.calls))
        self.core=Core();self.core.info.update(blocks=1,headers=True,bestblockhash=hashed(1));self.core.tip=hashed(1)
        with self.assertRaises(chain.CoreError):chain.require_current(self.core,'regtest')
        self.core=Core();self.snapshot['observation']['checkpoints'].pop()
        with self.assertRaises(chain.CoreError):self.select()
        self.core=Core();self.snapshot=snapshot()
        self.core.after_raw=lambda c:c.info.update(blocks=121,headers=121,bestblockhash=hashed(121))
        with self.assertRaises(chain.CoreError):self.select()

    def test_spent_changed_script_amount_and_coinbase_maturity(self):
        for change in [None,{},dict(bestblock='f'*64),dict(value='0.002'),dict(value='NaN'),
                       dict(scriptPubKey={'hex':'51'}),dict(scriptPubKey=None),dict(scriptPubKey=[]),
                       dict(confirmations=0),dict(confirmations=True),dict(coinbase=True,confirmations=99),
                       dict(coinbase='false')]:
            self.core=Core()
            if change is None:self.core.utxo=None
            elif not change:self.core.utxo={}
            else:self.core.utxo.update(change)
            with self.subTest(change=change),self.assertRaises(chain.CoreError):self.select()
            self.assertFalse(any(m=='getrawtransaction' for m,_ in self.core.calls))
        self.core=Core();self.core.utxo.update(coinbase=True,confirmations=100)
        self.assertEqual(self.select()[1],FUNDING)

    def test_pruned_file_fallback_still_requires_fresh_chain_and_unspent(self):
        self.core.fail='getrawtransaction'
        with self.assertRaises(chain.CoreError):self.select()
        self.core.calls=[]
        self.assertEqual(self.select(FUNDING)[1],FUNDING)
        self.assertFalse(any(m=='getrawtransaction' for m,_ in self.core.calls))
        self.assertIn(('gettxout',(TXID,0,True)),self.core.calls)
        self.core.utxo=None
        with self.assertRaises(chain.CoreError):self.select(FUNDING)
        self.core=Core();self.snapshot['observation']['view']['checked_at']=0
        with self.assertRaises(chain.CoreError):self.select(FUNDING)

    def test_malformed_raw_and_invalid_outpoints(self):
        for value in (None,[],{},'xx','0','ff'*512001,'AA'*10):
            self.core=Core();self.core.raw=value
            with self.assertRaises(chain.CoreError):self.select()
        for point in ('',TXID+':01',TXID+':-1',TXID+':4294967296',TXID.upper()+':0'):
            with self.assertRaises(ValueError):chain.payment_input(self.snapshot,self.core,point)
        for raw in (bytearray(FUNDING),b'',b'x'*512001):
            with self.assertRaises(ValueError):self.select(raw)


class TrackedFundingTests(unittest.TestCase):
    def test_external_input_competitors_retained_without_wallet_balance(self):
        from test_chain import FakeCore, transaction, snapshot as watch_snapshot
        core=FakeCore()
        # Neither the previous external coin nor the competing recipient is owned.
        core.block([transaction(50,[(200000,'0014'+'44'*20)])])
        core.pool[hashed(60)]=transaction(60,[(199000,'0014'+'55'*20)],[(50,0)])
        plain=chain.scan(watch_snapshot(),core)
        self.assertNotIn(hashed(60),plain['records'])
        snap=watch_snapshot();snap['tracked_outpoints']=[hashed(50)+':0']
        observed=chain.scan(snap,core)
        self.assertEqual(observed['records'][hashed(60)]['inputs'],[hashed(50)+':0'])
        self.assertEqual(observed['records'][hashed(60)]['status'],'pending')
        self.assertEqual(observed['view']['utxos'],[])
        self.assertEqual((observed['view']['confirmed'],observed['view']['pending'],observed['view']['available']),(0,0,0))
        core.block([core.pool.pop(hashed(60))])
        snap['observation']=observed
        confirmed=chain.scan(snap,core)
        self.assertEqual(confirmed['records'][hashed(60)]['status'],'confirmed')
        self.assertEqual(confirmed['view']['confirmed'],0)
        # Reorg drops the block but preserves the conflicting transaction history.
        core.blocks.pop();snap['observation']=confirmed
        orphaned=chain.scan(snap,core)
        self.assertEqual(orphaned['records'][hashed(60)]['status'],'orphaned')
        self.assertEqual(orphaned['view']['available'],0)

    def test_new_tracking_rescans_already_scanned_competing_spend(self):
        from test_chain import FakeCore, transaction, snapshot as watch_snapshot
        core=FakeCore();core.block([transaction(60,[(199000,'0014'+'55'*20)],[(50,0)])])
        snap=watch_snapshot();old=chain.scan(snap,core)
        self.assertNotIn(hashed(60),old['records'])
        snap['observation']=old;snap['tracked_outpoints']=[hashed(50)+':0']
        observed=chain.scan(snap,core)
        self.assertEqual(observed['records'][hashed(60)]['status'],'confirmed')
        self.assertEqual(observed['view']['confirmed'],0)
        self.assertEqual(observed['tracked_outpoints'],snap['tracked_outpoints'])

    def test_tracked_inputs_are_bounded_and_do_not_expand_rpc_capability(self):
        from test_chain import FakeCore, snapshot as watch_snapshot
        for bad in ('not-a-list',[hashed(1)+':01'],[hashed(1)+':4294967296'],[None],[hashed(1)+':0']*4097):
            snap=watch_snapshot();snap['tracked_outpoints']=bad;core=FakeCore()
            with self.assertRaises(ValueError):chain.scan(snap,core)
            self.assertEqual(core.calls,[])


class RPCCapabilityTests(unittest.TestCase):
    def setUp(self):
        self.core=Core();self.rpc=chain.CoreRPC('regtest','/unused/test-cookie')
        self.calls=[];self.policy=[dict(txid=FINAL_ID,allowed=True)]
        def request(method,params):
            self.calls.append((method,params))
            if method=='testmempoolaccept':return self.policy
            if method=='sendrawtransaction':return FINAL_ID
            return self.core.call(method,*params)
        self.patch=patch.object(self.rpc,'_request',side_effect=request);self.patch.start();self.addCleanup(self.patch.stop)

    def test_generic_call_never_gains_write_wallet_or_signing_capabilities(self):
        for method in ('sendrawtransaction','testmempoolaccept','walletprocesspsbt','signrawtransactionwithkey',
                       'createwallet','importprivkey','generatetoaddress'):
            with self.assertRaises(chain.CoreError):self.rpc.call(method,RAW.hex())
        self.assertEqual(self.calls,[])
        self.rpc.call('gettxout',TXID,0,True)
        self.assertEqual(self.calls[-1],('gettxout',(TXID,0,True)))

    def test_preflight_is_policy_only_and_broadcast_requires_explicit_method(self):
        result=self.rpc.preflight(RAW)
        self.assertEqual(result,dict(allowed=True,txid=FINAL_ID,reason=''))
        self.assertIn(('testmempoolaccept',([RAW.hex()],)),self.calls)
        self.assertNotIn('sendrawtransaction',[m for m,_ in self.calls])
        self.calls=[]
        self.assertEqual(self.rpc.broadcast(RAW),FINAL_ID)
        self.assertEqual(self.calls[-1],('sendrawtransaction',(RAW.hex(),)))
        self.assertIn('getblockchaininfo',[m for m,_ in self.calls])
        self.policy=[dict(txid=FINAL_ID,allowed=False,**{'reject-reason':'non-mandatory-script-verify-flag'})]
        self.assertFalse(self.rpc.preflight(RAW)['allowed'])

    def test_malformed_policy_response_and_unsynced_node_never_submit(self):
        for value in (None,{},[],[None],[{},{}],[{}],[{'allowed':True}],[dict(allowed=1,txid=FINAL_ID)],
                      [dict(allowed=True,txid=None)]):
            self.policy=value
            with self.subTest(value=value),self.assertRaises(chain.CoreError):self.rpc.preflight(RAW)
        self.calls=[];self.core.info['initialblockdownload']=True
        with self.assertRaises(chain.CoreError):self.rpc.broadcast(RAW)
        self.assertNotIn('sendrawtransaction',[m for m,_ in self.calls])
        for method in (self.rpc.preflight,self.rpc.broadcast):
            for raw in (b'',bytearray(RAW),b'x'*512001):
                with self.assertRaises(ValueError):method(raw)


if __name__=='__main__':unittest.main(verbosity=2)
