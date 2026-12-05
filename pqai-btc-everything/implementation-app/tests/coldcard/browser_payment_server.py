"""PUBLIC FIXTURE SERVER: synthetic Core observations; no real chain/mining claim.

Runs the actual WatchApp, Store, payment APIs and separately configured real
consensus executable. Only Core responses/history are test doubles.
"""
import argparse
from decimal import Decimal
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from qsb2.coldcard import payment, public, chain
from qsb2.coldcard.store import Store
from qsb2.coldcard.web import WatchApp, handler_for
from qsb2.tx import segwit_address

CASES=json.loads(Path(__file__).with_name('device-payment-v1.json').read_text())['cases']
HASHES=[chain.GENESIS['regtest'],'ab'*32,'cd'*32]


class PublicFixtureCore:
    network='regtest'
    def __init__(self):
        self.funding={payment.txid(bytes.fromhex(c['funding'])):c for c in CASES}
    def call(self, method, *params):
        if method=='getblockchaininfo':
            return dict(chain='regtest',blocks=2,headers=2,bestblockhash=HASHES[-1],initialblockdownload=False)
        if method=='getblockhash':return HASHES[params[0]]
        if method=='getrawtransaction':
            case=self.funding[params[0]]
            assert params[1:] == (False,HASHES[1])
            return case['funding']
        if method=='gettxout':
            case=self.funding[params[0]]
            assert params[1:] == (0,True)
            amount,script=payment.parse_tx(bytes.fromhex(case['funding']))['outputs'][0]
            return dict(bestblock=HASHES[-1],value=Decimal(amount)/100_000_000,
                        scriptPubKey={'hex':script.hex()},confirmations=2,coinbase=False)
        raise AssertionError('Unapproved synthetic Core call: '+method)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',required=True)
    parser.add_argument('--verifier',required=True)
    args=parser.parse_args()
    store=Store(args.db)
    labels={}
    for case in CASES:
        batch=case['batch'];wid=batch['wallet_id']
        label='Fixture '+batch['construction'];labels[batch['construction']]=label
        store.import_batch(public.encode_public(batch),label)
        snapshot=store.snapshot(wid)
        raw=bytes.fromhex(case['funding']);tx=payment.parse_tx(raw);txid=payment.txid(raw)
        record=dict(txid=txid,inputs=[],outputs=[dict(value=amount,script=script.hex()) for amount,script in tx['outputs']],
                    coinbase=False,height=1,blockhash=HASHES[1],status='confirmed')
        observation=dict(checkpoints=HASHES.copy(),records={txid:record},status='current',checked_at=int(time.time()),tip_height=2)
        scripts={v['script_pubkey']:(v['role'],v['index']) for v in snapshot['vaults']}
        observation['view']=chain._view(observation,scripts)
        assert store.save_observation(wid,snapshot['generation'],observation)
    # A distinct public profile supplies an unused target for the delayed-file
    # intent test. It has no synthetic deposit or chain observation.
    public_cases=json.loads(Path(__file__).with_name('public-v1-vectors.json').read_text())
    fresh=next(b for b in public_cases if b['network']=='regtest' and b['construction']=='legacy' and b['profile']==100)
    labels['fresh-legacy']='Fixture unused Legacy'
    store.import_batch(public.encode_public(fresh),labels['fresh-legacy'])
    app=WatchApp(store,{'regtest':PublicFixtureCore()},verifier=payment.ConsensusVerifier(args.verifier))
    server=ThreadingHTTPServer(('127.0.0.1',0),handler_for(app))
    print(json.dumps(dict(url=f'http://127.0.0.1:{server.server_address[1]}/?t={app.token}',
        recipient=segwit_address('regtest',0,b'\x22'*20),labels=labels,
        warning='PUBLIC FIXTURE CORE; NO CHAIN OR MINING CLAIM')),flush=True)
    try:server.serve_forever()
    finally:server.server_close()

if __name__=='__main__':main()
