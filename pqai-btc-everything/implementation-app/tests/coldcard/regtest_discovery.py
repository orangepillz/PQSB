#!/usr/bin/env python3
"""Explicit isolated Core benchmark. Public NDJSON only; no signing capability."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

p=argparse.ArgumentParser()
p.add_argument('--bitcoin-bin',type=Path,required=True)
p.add_argument('--public-ndjson',type=Path,required=True)
p.add_argument('--evidence',type=Path,required=True)
a=p.parse_args()
APP=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(APP))
from qsb2.coldcard.chain import CoreRPC
from qsb2.coldcard.store import Store
from qsb2.coldcard.discovery import import_stream
from qsb2.coldcard import bulk_scan as bulk
source_hashes={name:hashlib.sha256((APP/'qsb2/coldcard'/name).read_bytes()).hexdigest()
               for name in ('chain.py','bulk_scan.py','store.py','public.py','discovery.py')}

with tempfile.TemporaryDirectory(prefix='pqsb-bulk-regtest-') as directory:
    folder=Path(directory)
    store=Store(folder/'watch.sqlite')
    started=time.monotonic()
    with a.public_ndjson.open('rb') as stream:imported=import_stream(store,stream)
    import_seconds=time.monotonic()-started
    print('Imported public sweep in',import_seconds,'seconds',flush=True)
    ids=imported['wallet_ids'];wallets=store.wallets()
    assert len(ids)==104 and sum(len(w['vaults']) for w in wallets)==3328
    assert all(w['network']=='regtest' for w in wallets)
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1',0));port=reservation.getsockname()[1]
    common=['-regtest',f'-datadir={folder}',f'-rpcport={port}']
    log=(folder/'core.log').open('wb')
    process=subprocess.Popen([str(a.bitcoin_bin/'bitcoind'),*common,'-server=1','-listen=0',
        '-connect=0','-dnsseed=0','-discover=0','-listenonion=0','-rpcbind=127.0.0.1',
        '-rpcallowip=127.0.0.1'],stdout=log,stderr=subprocess.STDOUT)
    def cli(method,*params):
        out=subprocess.run([str(a.bitcoin_bin/'bitcoin-cli'),*common,method,*map(str,params)],
                           capture_output=True,text=True,timeout=30)
        if out.returncode:raise RuntimeError(out.stderr)
        try:return json.loads(out.stdout)
        except ValueError:return out.stdout.strip()
    try:
        deadline=time.monotonic()+30
        while True:
            try:cli('getblockchaininfo');break
            except RuntimeError:
                if time.monotonic()>deadline or process.poll() is not None:raise
                time.sleep(.1)
        # Mine directly to a public PQSB SegWit address; no faucet/private wallet.
        mining=next(v['address'] for w in wallets if w['construction']=='segwit-pins'
                    for v in w['vaults'] if v.get('address'))
        cli('generatetoaddress',101,mining)
        class Counted(CoreRPC):
            def __init__(self):
                super().__init__('regtest',folder/'regtest/.cookie',f'http://127.0.0.1:{port}')
                self.counts=Counter()
            def call(self,method,*params):
                self.counts[method]+=1
                return super().call(method,*params)
        rpc=Counted();started=time.monotonic()
        totals=Counter();rounds=0
        while True:
            result=bulk.scan_batch(store,ids,rpc,max_blocks=200)
            rounds+=1
            print('Round',rounds,'frontier',result['round_start'],'wallets',len(result['wallets']),'complete',result['complete'],flush=True)
            failed=[(w,v) for w,v in result['wallets'].items() if v['status']=='unavailable']
            if failed:
                errors={w:store.snapshot(w)['observation'].get('error') for w,_ in failed}
                raise RuntimeError(str(errors))
            for key in ('body_fetches','body_cache_hits','temporary_bytes'):totals[key]+=result[key]
            if result['complete']:break
            assert rounds<30 and not result['canceled'],result
        elapsed=time.monotonic()-started
        assert result['complete'],result
        assert rpc.counts['getblock']==102,rpc.counts
        assert sum(w['observation']['view']['confirmed'] for w in store.wallets())>0
        # New Store instance proves persisted checkpoints, not an in-memory cache.
        store=Store(folder/'watch.sqlite');rpc.counts.clear();started=time.monotonic()
        resumed=bulk.scan_batch(store,ids,rpc,max_blocks=200)
        restart_seconds=time.monotonic()-started
        assert resumed['complete'] and rpc.counts['getblock']==0
        tip=cli('getbestblockhash');cli('invalidateblock',tip)
        reorg=bulk.scan_batch(store,ids,rpc,max_blocks=200)
        assert reorg['complete']
        evidence=dict(scope='Isolated Core regtest; public recovery metadata; no secrets or signing',
            wallets=104,vaults=3328,blocks=102,import_seconds=import_seconds,
            scan_seconds=elapsed,restart_seconds=restart_seconds,rounds=rounds,totals=dict(totals),first=result,
            restart=resumed,reorg_complete=reorg['complete'],source_sha256=source_hashes,
            public_sweep_sha256=hashlib.sha256(a.public_ndjson.read_bytes()).hexdigest())
        a.evidence.write_text(json.dumps(evidence,indent=2)+'\n');print(json.dumps({k:v for k,v in evidence.items() if k not in ('first','restart')},indent=2))
    finally:
        if 'rpc' in locals():rpc.close()
        try:cli('stop')
        except Exception:process.terminate()
        try:process.wait(timeout=15)
        except subprocess.TimeoutExpired:process.kill();process.wait()
        log.close()
