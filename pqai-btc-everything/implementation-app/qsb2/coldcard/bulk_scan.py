"""Public recovery batch scanner; preserves the existing wallet scanner.

Only content-addressed transaction/block bodies are shared. Chain identity,
height->hash, synchronization and mempool membership are ALWAYS read live.
"""
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import tempfile
import time
from .chain import CoreError, scan

MAX_WALLETS = 104
MAX_VAULTS = 3328
MAX_CACHE_BYTES = 256 * 1024 * 1024
MAX_ITEM_BYTES = 32 * 1024 * 1024


class SharedBodies:
    def __init__(self, rpc, directory, cancel, budget=MAX_CACHE_BYTES):
        self.rpc, self.directory, self.cancel = rpc, Path(directory), cancel
        self.network = rpc.network
        self.budget, self.size = budget, 0
        self.fetches, self.hits = 0, 0
        self.stopped = False
        self.failure = None

    def call(self, method, *params):
        if self.failure is not None:
            raise CoreError(self.failure)
        if self.cancel():
            self.stopped = True
            raise CoreError('Recovery scan canceled; saved coverage remains provisional')
        cacheable = ((method == 'getblock' and len(params) == 2 and params[1] == 2)
                     or (method == 'getrawtransaction' and len(params) == 2 and params[1] is True))
        if not cacheable:
            return self.rpc.call(method, *params)
        name = hashlib.sha256(json.dumps([method, params]).encode()).hexdigest()
        path = self.directory / name
        try:
            if path.exists():
                self.hits += 1
                with path.open() as stream:
                    return json.load(stream, parse_float=Decimal)
            value = self.rpc.call(method, *params)
            if method == 'getblock':
                value = {key: value[key] for key in ('hash', 'height', 'tx')} | (
                    {'previousblockhash': value['previousblockhash']} if 'previousblockhash' in value else {})
                value['tx'] = [{key: tx[key] for key in ('txid', 'vin', 'vout')} for tx in value['tx']]
            if method == 'getrawtransaction':
                # Only transaction content consumed by _record is shared; never
                # cache confirmations, blockhash or other mutable metadata.
                value = {key: value[key] for key in ('txid', 'vin', 'vout')}
            encoded = json.dumps(value, default=lambda x: str(x) if isinstance(x, Decimal) else _invalid(),
                                 separators=(',', ':')).encode()
            if len(encoded) > MAX_ITEM_BYTES or self.size + len(encoded) > self.budget:
                self.failure = 'Recovery scan cache limit; retry with a smaller block chunk'
                raise CoreError(self.failure)
            path.write_bytes(encoded)
            self.size += len(encoded)
            self.fetches += 1
            return value
        except OSError:
            self.failure = 'Recovery scan temporary storage unavailable'
            raise CoreError(self.failure) from None


def _invalid():
    raise ValueError('Invalid Core response type')


def scan_batch(store, wallet_ids, rpc, *, max_blocks=100, max_mempool=20_000,
               cancel=lambda: False, progress=lambda event: None,
               tracked_outpoints=None, cache_budget=MAX_CACHE_BYTES):
    """One bounded resumable step; caller serializes scans and owns UI worker.

    IDs are an explicit selected public set, never inferred from private keys.
    Persist each existing scanner observation using its unchanged generation CAS.
    Return coverage only when ALL original generations still match AND all views
    are current at the SAME tip. A later call resumes persisted checkpoints.
    `tracked_outpoints(snapshot)` supplies existing public funding input tracking.
    Cancellation is checked before every RPC/cache read and between wallets.
    Progress callback receives no transaction bodies and must not raise.
    """
    if (type(wallet_ids) not in (list, tuple) or not 1 <= len(wallet_ids) <= MAX_WALLETS
            or any(type(w) is not str for w in wallet_ids) or len(set(wallet_ids)) != len(wallet_ids)):
        raise ValueError('Select 1..104 distinct wallet IDs')
    if type(max_blocks) is not int or not 1 <= max_blocks <= 2000:
        raise ValueError('scan chunk must be 1..2000 blocks')
    if type(cache_budget) is not int or not MAX_ITEM_BYTES <= cache_budget <= MAX_CACHE_BYTES:
        raise ValueError('cache budget must be 32..256 MiB')
    generations, frontiers, vault_count = {}, [], 0
    for wallet_id in wallet_ids:
        snapshot = store.snapshot(wallet_id)
        vault_count += len(snapshot['vaults'])
        if snapshot['network'] != rpc.network or vault_count > MAX_VAULTS:
            raise ValueError('Batch requires one network and at most 3328 vaults')
        generations[wallet_id] = snapshot['generation']
        tracked = tracked_outpoints(snapshot) if tracked_outpoints else snapshot.get('tracked_outpoints', ())
        observed = snapshot.get('observation') or {}
        new_tracking = set(tracked) - set(observed.get('tracked_outpoints', ()))
        frontiers.append(0 if new_tracking else len(observed.get('checkpoints', ())))
        del observed, snapshot
    frontier = min(frontiers)
    # At most eight worst-case 32 MiB bodies in the default budget. Lagging
    # wallets catch up before advanced wallets can consume another chunk.
    limit = min(max_blocks, max(1, cache_budget // MAX_ITEM_BYTES))
    ahead = [f - frontier for f in frontiers if f > frontier]
    if ahead: limit = min(limit, min(ahead))
    results, tips = {}, set()
    complete = True
    with tempfile.TemporaryDirectory(prefix='pqsb-public-scan-') as directory:
        shared = SharedBodies(rpc, directory, cancel, cache_budget)
        for number, wallet_id in enumerate(wallet_ids):
            if frontiers[number] != frontier:
                complete = False
                continue
            if cancel():
                shared.stopped = True
                complete = False
                break
            snapshot = store.snapshot(wallet_id)
            if snapshot['generation'] != generations[wallet_id]:
                complete = False
                del snapshot
                continue
            if tracked_outpoints is not None:
                snapshot['tracked_outpoints'] = tracked_outpoints(snapshot)
            state = scan(snapshot, shared, max_blocks=limit, max_mempool=max_mempool)
            saved = store.save_observation(wallet_id, snapshot['generation'], state)
            view = state['view']
            current = saved and view['complete_history'] and not view['provisional']
            complete = complete and current
            if state['checkpoints']:
                tips.add((len(state['checkpoints']) - 1, state['checkpoints'][-1]))
            results[wallet_id] = dict(saved=saved, generation=snapshot['generation'],
                                     status=view['status'], scanned_height=view['scanned_height'],
                                     tip_height=view['tip_height'],checked_at=view['checked_at'])
            progress(dict(completed_wallets=len(results), total_wallets=len(wallet_ids),
                          wallet_id=wallet_id, **results[wallet_id]))
            del snapshot, state, view
            if shared.stopped:
                complete = False
                break
        # Catch imports/clears of an already-saved wallet during a later scan.
        changed = []
        for w in wallet_ids:
            generation = store.generation(w) if hasattr(store,'generation') else store.snapshot(w)['generation']
            if generation != generations[w]: changed.append(w)
        complete = bool(complete and len(results) == len(wallet_ids) and not changed and len(tips) == 1)
        if complete:
            # A shared body is immutable, but the common checkpoint may have
            # become stale while another wallet was scanned. Never cache this.
            try:
                height, tip = next(iter(tips))
                info = shared.call('getblockchaininfo')
                complete = (info['chain'] == rpc.network and info['blocks'] == height
                            and info['headers'] == height and info['initialblockdownload'] is False
                            and info['bestblockhash'] == tip and shared.call('getblockhash', height) == tip)
            except (CoreError, KeyError, TypeError):
                complete = False
        # Check the oldest observation at final completion time, not at an
        # earlier per-wallet read that can itself age while later wallets scan.
        if complete and any(time.time()-v['checked_at']>120 for v in results.values()):
            complete = False
        return dict(complete=complete, canceled=shared.stopped, changed_generations=changed,
                    wallets=results, body_fetches=shared.fetches, body_cache_hits=shared.hits,
                    temporary_bytes=shared.size, total_wallets=len(wallet_ids),
                    round_start=frontier, round_blocks=limit)
