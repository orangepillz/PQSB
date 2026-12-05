"""Public-only C2 flows; signed fixtures originate from real F4 native tests.

Consensus is a separate explicit executable option. Test verifier doubles prove
state gating only, never claim Bitcoin script validity.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from qsb2.coldcard import payment as P, funding as F, public
from qsb2.coldcard.psbt import PSBT,proprietary
from qsb2.coldcard.store import Store
from qsb2.tx import segwit_address

HERE=Path(__file__).parent
CASES=json.loads((HERE/'device-payment-v1.json').read_text())['cases']
ALL=json.loads((HERE/'public-v1-vectors.json').read_text())
VERIFIER=None


def fake_funding(script,amount=100000):
    return P.serialize_tx(dict(version=2,locktime=0,inputs=[dict(prevout=b'\x11'*32+bytes(4),script_sig=b'',witness=[],sequence=0xffffffff)],outputs=[(amount,script)]))


class PaymentTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=Store(Path(self.tmp.name)/'watch.sqlite')
        self.case=CASES[0]; self.wallet=self.case['batch'];self.wid=self.wallet['wallet_id']
        self.store.import_batch(public.encode_public(self.wallet))
        self.recipient=segwit_address('regtest',0,b'\x22'*20)
    def prepare(self,request_id='pay',**changes):
        args=dict(funding_tx=bytes.fromhex(self.case['funding']),vout=0,recipient=self.recipient,amount=89000,fee=1000,request_id=request_id)
        args.update(changes)
        return self.store.prepare_payment(self.wid,'receive','0',**args)

    def test_all_26_public_builds_without_secret_constructors(self):
        for batch in ALL:
            code=bytes.fromhex(public.reconstruct_public(batch)[0]['script_pubkey'])
            address=segwit_address(batch['network'],0,b'\x22'*20)
            with patch('qsb2.p2wsh_pins.PinLock.generate',side_effect=AssertionError('secret operation')),patch('qsb2.legacy_four.Lock.generate',side_effect=AssertionError('secret operation')):
                raw=P.build_payment(batch,'receive','0',fake_funding(code),0,address,99000,1000)
                checked=P.inspect_request(raw,batch)
            self.assertEqual(checked['fee'],1000);self.assertLessEqual(len(raw),32768)
            self.assertEqual(checked['coordinates'],P.coordinates(batch,batch['vaults'][0]))

    def test_real_device_results_both_constructions_selected_original(self):
        for case in CASES:
            original=bytes.fromhex(case['original']); signed=bytes.fromhex(case['signed_psbt']); raw=bytes.fromhex(case['raw'])
            P.inspect_request(original,case['batch'])
            for kind,value in [('P',signed),('T',raw)]:
                result=P.reconcile(original,value,kind,verifier=VERIFIER)
                self.assertEqual(result['raw'],raw)
                self.assertEqual(result['psbt'],signed)
                self.assertEqual(result['verified'],VERIFIER is not None)
            bad=PSBT.parse(signed);bad.global_map[b'\xfa']=b'added unknown'
            with self.assertRaises(ValueError):P.reconcile(original,bad.serialize(),'P')
            for mutation in ('recipient','amount','prevout','nonce'):
                bad=P.parse_tx(raw)
                if mutation=='recipient':bad['outputs'][0]=(bad['outputs'][0][0],b'\0\x14'+b'\x33'*20)
                if mutation=='amount':bad['outputs'][0]=(bad['outputs'][0][0]-1,bad['outputs'][0][1])
                if mutation=='prevout':bad['inputs'][0]['prevout']=b'x'*36
                if mutation=='nonce':bad['locktime']=0
                with self.assertRaises(ValueError):P.reconcile(original,P.serialize_tx(bad),'T')
            if VERIFIER:
                bad=P.parse_tx(raw)
                item=bad['inputs'][0]
                if item['witness']:item['witness'][0]=b'broken'
                else:item['script_sig']=b'broken'
                with self.assertRaises(ValueError):P.reconcile(original,P.serialize_tx(bad),'T',verifier=VERIFIER)

    def test_atomic_retry_and_vault_not_outpoint_reservation(self):
        first=self.prepare();self.assertEqual(first['state'],'prepared')
        self.assertEqual(first,self.prepare())
        self.assertEqual(self.store.payment_request('pay'),bytes.fromhex(self.case['original']))
        self.assertEqual(self.store.payment('pay')['state'],'awaiting-signature')
        retry=dict(wallet_id=self.wid,outpoint=first['outpoint'],recipient=self.recipient,amount=89000,fee=1000,change=True)
        self.assertEqual(self.store.retry_payment('pay',**retry),self.store.payment('pay'))
        with self.assertRaises(ValueError):self.store.retry_payment('pay',**dict(retry,fee=1001))
        with self.assertRaises(ValueError):self.prepare(amount=88000,fee=2000)
        self.store.cancel_payment('pay')
        with self.assertRaises(ValueError):self.prepare('other')
        different=P.parse_tx(bytes.fromhex(self.case['funding']));different['locktime']=1
        with self.assertRaises(ValueError):self.prepare('another-outpoint',funding_tx=P.serialize_tx(different))
        with self.assertRaises(ValueError):self.store.allocate(self.wid,'change','new-change')
        self.assertEqual(Store(self.store.path).payment('pay')['state'],'cancelled')

    def test_preexisting_change_allocation_cannot_be_reused_as_fresh(self):
        ident='payment-change-'+hashlib.sha256(b'pay').hexdigest()
        self.store.allocate(self.wid,'change',ident)
        with self.assertRaises(ValueError):self.prepare()
        self.assertEqual(self.store.payments(self.wid),[])

    def test_atomic_failure_and_race(self):
        before=self.store.backup()
        with self.assertRaises(ValueError):self.prepare(recipient='not-an-address')
        self.assertEqual(self.store.backup(),before)
        with self.assertRaises(ValueError):self.prepare(expected_outpoint='00'*32+':0')
        def call(i):
            try:return self.prepare('parallel-'+str(i))
            except ValueError:return None
        with ThreadPoolExecutor(max_workers=4) as pool: result=list(pool.map(call,range(4)))
        self.assertEqual(sum(r is not None for r in result),1)
        self.assertEqual(len(self.store.payments(self.wid)),1)

    def test_no_verifier_no_authority_then_exact_result_state_and_restore(self):
        self.prepare(); signed=bytes.fromhex(self.case['signed_psbt'])
        result=self.store.accept_result('pay',signed)
        self.assertFalse(result['verified']); self.assertEqual(self.store.payment('pay')['state'],'prepared')
        with self.assertRaises(ValueError):self.store.payment_result('pay')
        with self.assertRaises(ValueError):self.store.mark_payment('pay','broadcast','0'*64)
        verifier=VERIFIER or (lambda *args:True) # Explicit state-machine capability model.
        authorized=self.store.accept_result('pay',signed,verifier=verifier)
        self.assertEqual(authorized['state'],'authorized')
        self.assertEqual(self.store.payment_result('pay','T').hex(),self.case['raw'])
        self.assertEqual(self.store.payment_result('pay','P'),signed)
        self.assertEqual(self.store.accept_result('pay',bytes.fromhex(self.case['raw']),'T',verifier),authorized)
        with self.assertRaises(ValueError):self.store.mark_payment('pay','broadcast','0'*64)
        sent=self.store.mark_payment('pay','broadcast',authorized['txid'])
        self.assertEqual(sent['state'],'broadcast')
        self.store.mark_payment('pay','confirmed',authorized['txid'],blockhash='11'*32)
        self.store.mark_payment('pay','conflicted',authorized['txid'])
        restored=Store(Path(self.tmp.name)/'restored.sqlite');restored.restore(self.store.backup())
        saved=restored.payment('pay');self.assertEqual(saved['state'],'awaiting-signature');self.assertFalse(saved['verified']);self.assertTrue(saved['verification_required'])
        with self.assertRaises(ValueError):restored.payment_result('pay')
        with self.assertRaises(ValueError):restored.mark_payment('pay','broadcast',authorized['txid'])
        self.assertTrue(restored.reverify_saved_result('pay',verifier)['verified'])
        self.assertEqual(restored.payment_result('pay'),bytes.fromhex(self.case['raw']))

    def test_unsigned_request_forbids_global_xpub_matching_device_policy(self):
        p=PSBT.parse(bytes.fromhex(self.case['original']))
        p.global_map[b'\x01'+b'x'*78]=b'\0'*4
        p.global_map[proprietary(2)]=P.binding(p)
        with self.assertRaisesRegex(ValueError,'unsupported PSBT standard'):
            P.inspect_request(p.serialize(),self.wallet)

    def test_address_amount_funding_and_device_cap(self):
        for amount in (True,1.0,'1',-1,P.MAX_MONEY+1):
            with self.assertRaises(ValueError):self.prepare(amount=amount)
        for address in (self.recipient[:-1]+'x','bC'+self.recipient[2:],segwit_address('main',0,b'\x22'*20)):
            with self.assertRaises(ValueError):self.prepare(recipient=address)
        fund=P.parse_tx(bytes.fromhex(self.case['funding']));fund['outputs'][0]=(100000,b'\x51')
        with self.assertRaises(ValueError):self.prepare(funding_tx=P.serialize_tx(fund))
        p=PSBT.parse(bytes.fromhex(self.case['original']));p.global_map[b'\xfa']=b'x'*32768;p.global_map[proprietary(2)]=P.binding(p)
        with self.assertRaises(ValueError):P.inspect_request(p.serialize())

    def test_funding_rejects_taproot_and_unsupported_input_envelopes(self):
        batch=CASES[1]['batch']
        target=bytes.fromhex(public.reconstruct_public(batch)[0]['script_pubkey'])
        for source in (b'\x51\x20'+b'\x22'*32,b'\xa9\x14'+b'\x22'*20+b'\x87',
                       b'\x00\x20'+b'\x22'*32,b'\x51'):
            prev=fake_funding(source,200000)
            tx=dict(version=2,locktime=0,inputs=[dict(prevout=P.dsha(prev)+bytes(4),script_sig=b'',witness=[],sequence=0xffffffff)],
                    outputs=[(100000,target),(99000,b'\0\x14'+b'\x55'*20)])
            original=PSBT({b'\0':P.serialize_tx(tx)},[{b'\0':prev}],[{},{}]).serialize()
            with self.subTest(source=source.hex()),self.assertRaises(ValueError):
                F.build_funding(original,[],batch,'receive','0',100000,1000,self.recipient)
            signed=PSBT.parse(original);signed.inputs[0][b'\x08']=b'\1\1x'
            with patch.object(P,'verify_consensus',side_effect=AssertionError('unsupported envelope must not reach verifier')):
                with self.assertRaises(ValueError):F.reconcile(original,signed.serialize(),'P',verifier='/not-invoked')
                tx['inputs'][0]['witness']=[b'x']
                with self.assertRaises(ValueError):F.reconcile(original,P.serialize_tx(tx),'T',verifier='/not-invoked')

    def test_external_funding_two_public_fixture_signatures_and_restore(self):
        # Isolated test-only ordinary signer using an explicitly compromised key.
        # Production funding.py never imports these ECC signing helpers.
        from qsb2 import ecc
        from qsb2.script import hash160,push
        from qsb2.tx import Tx,Input
        key=7;pub=ecc.compress(ecc.mul(key));source=b'\x76\xa9\x14'+hash160(pub)+b'\x88\xac'
        first=fake_funding(source,200000)
        other=P.parse_tx(fake_funding(b'\0\x14'+hash160(pub),150000));other['locktime']=1;second=P.serialize_tx(other)
        batch=CASES[1]['batch'];self.store.import_batch(public.encode_public(batch))
        inputs=[dict(prevout=P.dsha(raw)+bytes(4),script_sig=b'',witness=[],sequence=0xffffffff) for raw in (first,second)]
        template=PSBT({b'\0':P.serialize_tx(dict(version=2,locktime=0,inputs=inputs,outputs=[(349000,b'\x51')]))},
                      [{b'\0':first},{b'\0':second}],[{}]).serialize()
        self.store.prepare_funding(batch['wallet_id'],'receive','0',template_psbt=template,previous_txs=[],
                                   amount=100000,fee=1000,external_change_address=self.recipient,request_id='external')
        original=self.store.funding_request('external');p=PSBT.parse(original);tx=P.parse_tx(p.global_map[b'\0'])
        oracle=Tx(tx['version'],tx['locktime']);oracle.outputs=tx['outputs']
        oracle.inputs=[Input(item['prevout'][:32][::-1].hex(),0,item['sequence']) for item in tx['inputs']]
        p.inputs[0][b'\x07']=push(ecc.der(*ecc.sign(key,oracle.legacy_digest(0,source))))+push(pub)
        witness_sig=ecc.der(*ecc.sign(key,oracle.bip143_digest(1,source,150000)))
        p.inputs[1][b'\x08']=bytes((2,len(witness_sig)))+witness_sig+bytes((len(pub),))+pub
        check=F.reconcile(original,p.serialize(),'P',verifier=VERIFIER)
        self.assertEqual(check['verified'],VERIFIER is not None)
        self.assertEqual(F.reconcile(original,check['raw'],'T',verifier=VERIFIER)['raw'],check['raw'])
        verifier=VERIFIER or (lambda *args:True)
        authorized=self.store.accept_funding_result('external',p.serialize(),verifier=verifier)
        self.assertTrue(authorized['verified'])
        self.assertEqual(self.store.funding_result('external','P'),p.serialize())
        restored=Store(Path(self.tmp.name)/'fund-restored.sqlite');restored.restore(self.store.backup())
        self.assertFalse(restored.funding('external')['verified'])
        self.assertTrue(restored.reverify_saved_funding('external',verifier)['verified'])
        if VERIFIER:
            bad=PSBT.parse(p.serialize());bad.inputs[1][b'\x07']=b'broken'
            with self.assertRaises(ValueError):F.reconcile(original,bad.serialize(),'P',verifier=VERIFIER)

    def test_restore_tampering_rolls_back_and_keeps_pending_intents(self):
        self.prepare(); backup=json.loads(self.store.backup())
        for mutation in ('summary','original','result'):
            changed=copy.deepcopy(backup);record=changed['wallets'][0]['payments'][0]
            if mutation=='summary':record['summary']['amount']-=1
            elif mutation=='original':record['original_hex']=record['original_hex'][:-2]+'ff'
            else:record['result_raw_hex']='00'
            target=Store(Path(self.tmp.name)/('bad-'+mutation+'.sqlite'))
            with self.assertRaises(ValueError):target.restore(json.dumps(changed))
            self.assertEqual(target.wallets(),[])
        restored=Store(Path(self.tmp.name)/'pending.sqlite');restored.restore(json.dumps(backup))
        self.assertEqual(restored.payment('pay')['state'],'awaiting-signature')
        with self.assertRaises(ValueError):restored.prepare_payment(self.wid,'receive','0',funding_tx=bytes.fromhex(self.case['funding']),vout=0,
            recipient=self.recipient,amount=89000,fee=1000,request_id='fresh')

    def test_funding_target_never_reissued_after_observation_or_allocation(self):
        batch=CASES[1]['batch'];wid=batch['wallet_id']
        self.store.import_batch(public.encode_public(batch))
        prev=fake_funding(b'\0\x14'+b'\x44'*20,200000)
        tx=dict(version=2,locktime=0,inputs=[dict(prevout=P.dsha(prev)+bytes(4),script_sig=b'',witness=[],sequence=0xffffffff)],outputs=[(199000,b'\0\x14'+b'\x55'*20)])
        template=PSBT({b'\0':P.serialize_tx(tx)},[{b'\0':prev}],[{}]).serialize()
        kwargs=dict(template_psbt=template,previous_txs=[],amount=100000,fee=1000,external_change_address=self.recipient,request_id='second-funding')
        script=public.reconstruct_public(batch)[0]['script_pubkey']
        observation=dict(records={'11'*32:dict(outputs=[dict(value=100000,script=script)],status='confirmed')})
        snap=self.store.snapshot(wid)
        self.assertTrue(self.store.save_observation(wid,snap['generation'],observation))
        with self.assertRaises(ValueError):self.store.prepare_funding(wid,'receive','0',**kwargs)
        self.store.clear_observation(wid)
        with self.assertRaises(ValueError):self.store.prepare_funding(wid,'receive','0',**kwargs)
        with self.assertRaises(ValueError):self.store.allocate(wid,'receive','reissue-observed')
        # Ordinary receive allocation also excludes a target from fresh funding.
        other=Store(Path(self.tmp.name)/'allocated.sqlite');other.import_batch(public.encode_public(batch))
        other.allocate(wid,'receive','first-receive')
        with self.assertRaises(ValueError):other.prepare_funding(wid,'receive','0',**kwargs)
        # Upgrade old cached observations before a rescan can erase their evidence.
        old=Store(Path(self.tmp.name)/'upgrade.sqlite');old.import_batch(public.encode_public(batch))
        with old._db(write=True) as db:
            db.execute('INSERT INTO observations VALUES(?,?,?)',(wid,old.wallet(wid)['generation'],json.dumps(observation)))
            db.execute('PRAGMA user_version=1')
        upgraded=Store(Path(self.tmp.name)/'upgrade.sqlite');upgraded.clear_observation(wid)
        with self.assertRaises(ValueError):upgraded.prepare_funding(wid,'receive','0',**kwargs)
        self.assertFalse(any(v['state']=='available' and v['role']=='receive' for v in upgraded.wallet(wid)['vaults']))

    def test_legacy_external_funding_persistence_and_presigned_rejection(self):
        batch=CASES[1]['batch']; self.store.import_batch(public.encode_public(batch))
        prev=fake_funding(b'\0\x14'+b'\x44'*20,200000)
        tx=dict(version=2,locktime=0,inputs=[dict(prevout=P.dsha(prev)+bytes(4),script_sig=b'',witness=[],sequence=0xffffffff)],outputs=[(199000,b'\0\x14'+b'\x55'*20)])
        template=PSBT({b'\0':P.serialize_tx(tx)},[{b'\0':prev}],[{}]).serialize()
        kwargs=dict(template_psbt=template,previous_txs=[],amount=100000,fee=1000,external_change_address=self.recipient,request_id='fund')
        record=self.store.prepare_funding(batch['wallet_id'],'receive','0',**kwargs)
        raw=self.store.funding_request('fund');p=PSBT.parse(raw);built=P.parse_tx(p.global_map[b'\0'])
        self.assertEqual(built['outputs'][0],(100000,bytes.fromhex(public.reconstruct_public(batch)[0]['script_pubkey'])))
        self.assertEqual(built['outputs'][1][0],99000)
        self.assertEqual(self.store.prepare_funding(batch['wallet_id'],'receive','0',**kwargs)['request_id'],'fund')
        p.inputs[0][b'\x07']=b'PUBLIC-TEST-NOT-A-SIGNATURE'
        result=self.store.accept_funding_result('fund',p.serialize())
        self.assertFalse(result['verified'])
        self.assertEqual(self.store.funding('fund')['state'],'awaiting-signature')
        with self.assertRaises(ValueError):F.build_funding(p.serialize(),[],batch,'receive','0',100000,1000,self.recipient)
        with self.assertRaises(ValueError):self.store.prepare_funding(batch['wallet_id'],'receive','0',**dict(kwargs,request_id='new'))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--consensus-verifier');args=parser.parse_args()
    if args.consensus_verifier:VERIFIER=P.ConsensusVerifier(args.consensus_verifier)
    unittest.main(argv=[sys.argv[0]],verbosity=2)
