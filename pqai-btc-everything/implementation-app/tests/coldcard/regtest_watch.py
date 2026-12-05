#!/usr/bin/env python3
"""Explicit, isolated Core integration. Faucet keys are disposable TEST ONLY.

This does not sign or spend PQSB. The imported public fixture is compromised.
"""
import argparse
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from qsb2.coldcard.chain import CoreRPC, scan
from qsb2.coldcard.store import Store


def run(bitcoin_bin):
    binaries = Path(bitcoin_bin).resolve()
    for name in ('bitcoind', 'bitcoin-cli'):
        if not (binaries / name).is_file():
            raise RuntimeError(f'required executable missing: {binaries / name}')
    with tempfile.TemporaryDirectory(prefix='pqsb-watch-regtest-') as directory:
        datadir = Path(directory)
        with socket.socket() as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
        common = ['-regtest', f'-datadir={datadir}', f'-rpcport={port}']
        command = [str(binaries / 'bitcoind'), *common, '-server=1', '-listen=0',
                   '-connect=0', '-dnsseed=0', '-discover=0', '-listenonion=0',
                   '-rpcbind=127.0.0.1', '-rpcallowip=127.0.0.1', '-fallbackfee=0.0002']
        with (datadir / 'process.log').open('wb') as log:
            process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
            def cli(method, *params, wallet=None):
                args = [str(binaries / 'bitcoin-cli'), *common]
                if wallet:
                    args.append(f'-rpcwallet={wallet}')
                output = subprocess.run(args + [method, *map(str, params)], capture_output=True,
                                        text=True, timeout=30)
                if output.returncode:
                    raise RuntimeError(f'{method}: {output.stderr.strip()}')
                try:
                    return json.loads(output.stdout)
                except json.JSONDecodeError:
                    return output.stdout.strip()
            try:
                deadline = time.monotonic() + 30
                while True:
                    if process.poll() is not None:
                        raise RuntimeError((datadir / 'process.log').read_text())
                    try:
                        info = cli('getblockchaininfo')
                        break
                    except RuntimeError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(0.1)
                assert info['chain'] == 'regtest'
                # Only this test harness creates a conventional private-key faucet.
                cli('createwallet', 'disposable-test-faucet')
                mining = cli('getnewaddress', wallet='disposable-test-faucet')
                cli('generatetoaddress', 101, mining)
                fixtures = json.loads(Path(__file__).with_name('public-v1-vectors.json').read_text())
                fixture = next(b for b in fixtures if b['network'] == 'regtest'
                               and b['construction'] == 'segwit-pins' and b['profile'] == 64)
                store = Store(datadir / 'watch.sqlite')
                imported = store.import_batch(json.dumps(fixture), 'PUBLIC TEST FIXTURE')
                wid = imported['wallet_id']
                allocation = store.allocate(wid, 'receive', 'first-test-request')
                rpc = CoreRPC('regtest', datadir / 'regtest' / '.cookie',
                              f'http://127.0.0.1:{port}', timeout=2)
                def observe():
                    snap = store.snapshot(wid)
                    state = scan(snap, rpc, max_blocks=2000)
                    assert store.save_observation(wid, snap['generation'], state)
                    return state['view']
                view = observe()
                assert view['status'] == 'current', view
                assert view['confirmed'] == view['pending'] == 0
                txid = cli('sendtoaddress', allocation['address'], '0.001', wallet='disposable-test-faucet')
                view = observe()
                assert (view['pending'], view['confirmed']) == (100000, 0), view
                assert any(h['txid'] == txid and h['status'] == 'pending' for h in view['history'])
                block = cli('generatetoaddress', 1, mining)[0]
                view = observe()
                assert (view['confirmed'], view['pending'], view['available']) == (100000, 0, 100000), view
                cli('invalidateblock', block)
                view = observe()
                assert (view['confirmed'], view['pending']) == (0, 100000), view
                assert store.allocate(wid, 'receive', 'first-test-request') == allocation
                try:
                    store.allocate(wid, 'receive', 'must-not-recycle')
                except ValueError as exc:
                    assert 'no available vaults' in str(exc)
                else:
                    raise AssertionError('funding reorg recycled an issued address')
                assert store.wallet(wid)['vaults'][0]['state'] == 'reserved'  # positive funding evidence survives reorg
                # Stop our own node: pending remains a provisional observation.
                cli('stop')
                process.wait(timeout=30)
                view = observe()
                assert view['status'] == 'unavailable' and view['provisional'], view
                assert view['pending'] == 100000 and view['available'] == 0, view
                assert Store(datadir / 'watch.sqlite').allocate(wid, 'receive', 'first-test-request') == allocation
                print('PASS: isolated Core regtest public import/allocation, funding, confirmation, reorg, offline preservation')
            finally:
                if process.poll() is None:
                    try:
                        cli('stop')
                        process.wait(timeout=15)
                    except (RuntimeError, subprocess.TimeoutExpired):
                        process.terminate()
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bitcoin-bin', required=True, help='directory containing bitcoind and bitcoin-cli')
    run(parser.parse_args().bitcoin_bin)
