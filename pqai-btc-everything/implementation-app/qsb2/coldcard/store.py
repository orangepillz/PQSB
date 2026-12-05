"""Transactional public-only watch-wallet storage; never a signing authority."""
from contextlib import contextmanager
import hashlib
import json
import os
import re
import sqlite3

from . import public

BACKUP_FORMAT = 'coldcard-pqsb-watch-backup'
MAX_BACKUP_BYTES = 32 * 1024 * 1024
_META = ('version', 'derivation_version', 'network', 'construction', 'profile',
         'account', 'wallet_tag', 'wallet_id')
_SCHEMA = '''
CREATE TABLE IF NOT EXISTS wallets (
 id TEXT PRIMARY KEY, metadata TEXT NOT NULL, label TEXT NOT NULL,
 account TEXT NOT NULL, generation INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS blocked_accounts (account TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS batches (digest TEXT PRIMARY KEY, wallet TEXT NOT NULL REFERENCES wallets(id), body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS vaults (
 wallet TEXT NOT NULL REFERENCES wallets(id), role TEXT NOT NULL, idx BLOB NOT NULL,
 body TEXT NOT NULL, funding TEXT NOT NULL, state TEXT NOT NULL,
 PRIMARY KEY(wallet,role,idx));
CREATE TABLE IF NOT EXISTS commitments (value TEXT PRIMARY KEY, owner TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS scripts (network TEXT NOT NULL, value TEXT NOT NULL, owner TEXT NOT NULL,
 PRIMARY KEY(network,value));
CREATE TABLE IF NOT EXISTS floors (wallet TEXT NOT NULL REFERENCES wallets(id), role TEXT NOT NULL, value TEXT NOT NULL,
 PRIMARY KEY(wallet,role));
CREATE TABLE IF NOT EXISTS allocations (request TEXT PRIMARY KEY, wallet TEXT NOT NULL REFERENCES wallets(id),
 role TEXT NOT NULL, idx BLOB NOT NULL, response TEXT NOT NULL, UNIQUE(wallet,role,idx));
CREATE TABLE IF NOT EXISTS observations (wallet TEXT PRIMARY KEY REFERENCES wallets(id), generation INTEGER NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS payments (
 request TEXT PRIMARY KEY, wallet TEXT NOT NULL REFERENCES wallets(id), role TEXT NOT NULL, idx BLOB NOT NULL,
 intent TEXT NOT NULL, summary TEXT NOT NULL, original BLOB NOT NULL,
 state TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 0, txid TEXT,
 result_raw BLOB, result_psbt BLOB, UNIQUE(wallet,role,idx));
CREATE TABLE IF NOT EXISTS fundings (
 request TEXT PRIMARY KEY, wallet TEXT NOT NULL REFERENCES wallets(id), role TEXT NOT NULL, idx BLOB NOT NULL,
 intent TEXT NOT NULL, summary TEXT NOT NULL, original BLOB NOT NULL,
 state TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 0, txid TEXT,
 result_raw BLOB, result_psbt BLOB, UNIQUE(wallet,role,idx));
'''


def _account_namespace(batch):
    # Preserve v1 database keys; enumerable v2 coordinates are a distinct domain.
    return 'v2:' + batch['wallet_id'] if batch['derivation_version'] == 2 else batch['account']


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)


def _label(value):
    if type(value) is not str or len(value) > 200 or any(ord(c) < 32 for c in value):
        raise ValueError('label must be text of at most 200 characters without control characters')
    return value


def _index(value, floor=False):
    if (type(value) is not str or not re.fullmatch('0|[1-9][0-9]{0,19}', value)
            or int(value) > public.UINT64_MAX + int(floor)):
        raise ValueError('invalid decimal coordinate')
    return int(value)


def _request(value):
    if type(value) is not str or not re.fullmatch('[A-Za-z0-9_-]{1,128}', value):
        raise ValueError('invalid allocation request identifier')
    return value


def _role(value):
    if type(value) is not str or value not in ('receive', 'change'):
        raise ValueError('invalid vault role')
    return value


def _exact(value, keys):
    if type(value) is not dict or set(value) != set(keys):
        raise ValueError('invalid backup fields')


class Store:
    """Use a fresh connection per operation: threads share only the database path."""
    def __init__(self, path):
        self.path = os.fspath(path)
        flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(self.path, flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        with self._db(write=True) as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1, 2, 3):
                raise ValueError('unsupported watch database version')
            for statement in _SCHEMA.split(';'):
                if statement.strip():
                    db.execute(statement)
            if version < 3:
                for cached in db.execute('SELECT wallet,body FROM observations').fetchall():
                    self._remember_funding(db,cached['wallet'],json.loads(cached['body']))
            db.execute('PRAGMA user_version=3')

    @contextmanager
    def _db(self, write=False):
        db = None
        try:
            db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield db
            db.commit()
        except sqlite3.Error:
            if db is not None:
                db.rollback()
            raise RuntimeError('watch storage unavailable; retry the same request') from None
        except BaseException:
            if db is not None:
                db.rollback()
            raise
        finally:
            if db is not None:
                db.close()

    def _detail(self, db, wallet_id):
        row = db.execute('SELECT * FROM wallets WHERE id=?', (wallet_id,)).fetchone()
        if row is None:
            raise ValueError('unknown wallet')
        result = json.loads(row['metadata'])
        result.update(label=row['label'], generation=row['generation'],
                      allocation_disabled=db.execute('SELECT 1 FROM blocked_accounts WHERE account=?', (row['account'],)).fetchone() is not None)
        result['vaults'] = [dict(json.loads(v['body']), **json.loads(v['funding']), state=v['state'])
                            for v in db.execute('SELECT * FROM vaults WHERE wallet=? ORDER BY role,idx', (wallet_id,))]
        observed = db.execute('SELECT body FROM observations WHERE wallet=? AND generation=?', (wallet_id, row['generation'])).fetchone()
        result['observation'] = json.loads(observed[0]) if observed else None
        from .chain import effective_view
        result['observation_view'] = effective_view(result['observation'])
        result['discovery_only'] = result['derivation_version'] == 2 and result['allocation_disabled']
        if result['derivation_version'] == 2:
            from .discovery import coverage
            result['discovery'] = coverage(result)
        return result

    def wallets(self):
        with self._db() as db:
            return [self._detail(db, row[0]) for row in db.execute('SELECT id FROM wallets ORDER BY id').fetchall()]

    def wallet(self, wallet_id):
        with self._db() as db:
            return self._detail(db, wallet_id)

    def wallet_index(self):
        """Small public descriptors; never materialize chain checkpoints/bodies."""
        with self._db() as db:
            result = []
            for row in db.execute('SELECT * FROM wallets ORDER BY id'):
                item = json.loads(row['metadata'])
                item.update(label=row['label'], generation=row['generation'],
                    vault_count=db.execute('SELECT COUNT(*) FROM vaults WHERE wallet=?',(row['id'],)).fetchone()[0],
                    allocation_disabled=db.execute('SELECT 1 FROM blocked_accounts WHERE account=?',(row['account'],)).fetchone() is not None)
                result.append(item)
            return result

    def generation(self, wallet_id):
        with self._db() as db:
            row = db.execute('SELECT generation FROM wallets WHERE id=?',(wallet_id,)).fetchone()
            if row is None: raise ValueError('Unknown wallet')
            return row[0]

    def snapshot(self, wallet_id):
        return self.wallet(wallet_id)

    def _import(self, db, batch, label, recovery=False):
        wallet_id = batch['wallet_id']
        account_key = _account_namespace(batch)
        metadata = _json({key: batch[key] for key in _META})
        existing = db.execute('SELECT metadata FROM wallets WHERE id=?', (wallet_id,)).fetchone()
        if existing and existing[0] != metadata:
            raise ValueError('wallet metadata conflict')
        if not existing:
            db.execute('INSERT INTO wallets(id,metadata,label,account) VALUES(?,?,?,?)', (wallet_id, metadata, label, account_key))
            for role in ('receive', 'change'):
                db.execute('INSERT INTO floors VALUES(?,?,?)', (wallet_id, role, '0'))
        if batch['derivation_version'] == 2 and (recovery or batch['purpose'] == 'discovery'):
            db.execute('INSERT OR IGNORE INTO blocked_accounts VALUES(?)', (account_key,))
            db.execute("UPDATE vaults SET state='quarantined' WHERE wallet=? AND state='available'",(wallet_id,))
        disabled = db.execute('SELECT 1 FROM blocked_accounts WHERE account=?', (account_key,)).fetchone() is not None
        added = False
        for vault, funding in zip(batch['vaults'], public.reconstruct_public(batch)):
            idx = int(vault['index']).to_bytes(8, 'big')
            owner = _json([wallet_id, vault['role'], vault['index']])
            body = _json(vault)
            old = db.execute('SELECT body FROM vaults WHERE wallet=? AND role=? AND idx=?', (wallet_id, vault['role'], idx)).fetchone()
            if old:
                if old[0] != body:
                    raise ValueError('public material conflicts at existing coordinate')
                continue
            values = [c for vector in vault['scalar_commitments'] for c in vector] + vault['auxiliary_commitments']
            for value in values:
                if db.execute('SELECT 1 FROM commitments WHERE value=?', (value,)).fetchone():
                    raise ValueError('commitment already belongs to another vault')
                db.execute('INSERT INTO commitments VALUES(?,?)', (value, owner))
            if db.execute('SELECT 1 FROM scripts WHERE network=? AND value=?', (batch['network'], funding['script_pubkey'])).fetchone():
                raise ValueError('script already belongs to another vault')
            db.execute('INSERT INTO scripts VALUES(?,?,?)', (batch['network'], funding['script_pubkey'], owner))
            floor = int(db.execute('SELECT value FROM floors WHERE wallet=? AND role=?', (wallet_id, vault['role'])).fetchone()[0])
            state = 'quarantined' if disabled or int(vault['index']) < floor else 'available'
            db.execute('INSERT INTO vaults VALUES(?,?,?,?,?,?)', (wallet_id, vault['role'], idx, body, _json(funding), state))
            added = True
        encoded = public.encode_public(batch)
        db.execute('INSERT OR IGNORE INTO batches VALUES(?,?,?)', (hashlib.sha256(encoded).hexdigest(), wallet_id, encoded.decode()))
        if added:
            db.execute('UPDATE wallets SET generation=generation+1 WHERE id=?', (wallet_id,))
            db.execute('DELETE FROM observations WHERE wallet=?', (wallet_id,))
        return wallet_id

    def import_batch(self, raw, label='', *, recovery=False):
        if type(recovery) is not bool: raise ValueError('recovery must be boolean')
        batch = public.parse_public(raw)
        label = _label(label)
        with self._db(write=True) as db:
            wallet_id = self._import(db, batch, label, recovery)
            result = self._detail(db, wallet_id)
        return result

    def _allocate(self, db, wallet_id, role, request_id):
        _role(role); _request(request_id)
        prior = db.execute('SELECT * FROM allocations WHERE request=?', (request_id,)).fetchone()
        if prior:
            if prior['wallet'] != wallet_id or prior['role'] != role:
                raise ValueError('allocation request reused with different intent')
            result = json.loads(prior['response'])
        else:
            detail = self._detail(db, wallet_id)
            if detail['allocation_disabled']:
                raise ValueError('restored account is allocation-disabled; verify a new account on Q')
            floor = int(db.execute('SELECT value FROM floors WHERE wallet=? AND role=?', (wallet_id, role)).fetchone()[0])
            row = None if floor > public.UINT64_MAX else db.execute(
                "SELECT * FROM vaults WHERE wallet=? AND role=? AND idx>=? AND state='available' ORDER BY idx LIMIT 1",
                (wallet_id, role, floor.to_bytes(8, 'big'))).fetchone()
            if row is None:
                raise ValueError('no available vaults; verify and import a new public batch from Q')
            index = int.from_bytes(row['idx'], 'big')
            result = dict(json.loads(row['funding']), wallet_id=wallet_id, request_id=request_id)
            db.execute("UPDATE vaults SET state='issued' WHERE wallet=? AND role=? AND idx=?", (wallet_id, role, row['idx']))
            db.execute('UPDATE floors SET value=? WHERE wallet=? AND role=?', (str(index + 1), wallet_id, role))
            db.execute('INSERT INTO allocations VALUES(?,?,?,?,?)', (request_id, wallet_id, role, row['idx'], _json(result)))
        return result

    def allocate(self, wallet_id, role, request_id):
        with self._db(write=True) as db:
            return self._allocate(db, wallet_id, role, request_id)

    def rename(self, wallet_id, label):
        label = _label(label)
        with self._db(write=True) as db:
            self._detail(db, wallet_id)
            db.execute('UPDATE wallets SET label=? WHERE id=?', (label, wallet_id))
            result = self._detail(db, wallet_id)
        return result

    def _remember_funding(self, db, wallet_id, observation):
        # Positive evidence permanently consumes a receiving coordinate, even
        # when a later rescan/reorg removes the cached observation. This is not
        # signing authority or a claim that the deposit remains confirmed.
        scripts={output['script'] for record in observation.get('records',{}).values()
                 for output in record.get('outputs',[])}
        for vault in db.execute('SELECT role,idx,funding,state FROM vaults WHERE wallet=?',(wallet_id,)).fetchall():
            if vault['state'] in ('available','issued') and json.loads(vault['funding'])['script_pubkey'] in scripts:
                self._retire(db,wallet_id,vault['role'],str(int.from_bytes(vault['idx'],'big')))

    def save_observation(self, wallet_id, generation, observation):
        if type(generation) is not int or generation < 0 or type(observation) is not dict:
            raise ValueError('invalid scanner observation')
        body = _json(observation)
        with self._db(write=True) as db:
            row = db.execute('SELECT generation FROM wallets WHERE id=?', (wallet_id,)).fetchone()
            if row is None:
                raise ValueError('unknown wallet')
            matched = row[0] == generation
            if matched:
                self._remember_funding(db,wallet_id,observation)
                db.execute('INSERT OR REPLACE INTO observations VALUES(?,?,?)', (wallet_id, generation, body))
        return matched

    def clear_observation(self, wallet_id):
        with self._db(write=True) as db:
            self._detail(db, wallet_id)
            db.execute('DELETE FROM observations WHERE wallet=?', (wallet_id,))
            db.execute('UPDATE wallets SET generation=generation+1 WHERE id=?', (wallet_id,))

    def _record(self, db, request_id, table='payments'):
        row=db.execute(f'SELECT * FROM {table} WHERE request=?',(_request(request_id),)).fetchone()
        if row is None: raise ValueError('unknown selected request')
        value=json.loads(row['summary'])
        value.update(state=row['state'],verified=bool(row['verified']),txid=row['txid'],
                     verification_required=not bool(row['verified']) and row['result_raw'] is not None)
        return value

    def payment(self, request_id):
        with self._db() as db: return self._record(db,request_id)

    def payments(self, wallet_id):
        with self._db() as db:
            self._detail(db,wallet_id)
            return [self._record(db,r[0]) for r in db.execute('SELECT request FROM payments WHERE wallet=? ORDER BY request',(wallet_id,)).fetchall()]

    def _retire(self, db, wallet_id, role, index):
        idx=int(index).to_bytes(8,'big')
        db.execute("UPDATE vaults SET state='reserved' WHERE wallet=? AND role=? AND idx=?",(wallet_id,role,idx))
        floor=int(db.execute('SELECT value FROM floors WHERE wallet=? AND role=?',(wallet_id,role)).fetchone()[0])
        db.execute('UPDATE floors SET value=? WHERE wallet=? AND role=?',(str(max(floor,int(index)+1)),wallet_id,role))

    def retry_payment(self, request_id, *, wallet_id, outpoint, recipient, amount, fee, change, funding_tx=None):
        from . import payment
        _request(request_id); payment.sats(amount,positive=True); payment.sats(fee)
        if type(change) is not bool: raise ValueError('change must be a boolean')
        with self._db() as db:
            row=db.execute('SELECT * FROM payments WHERE request=?',(request_id,)).fetchone()
            if row is None: return None
            intent=json.loads(row['intent']); summary=json.loads(row['summary'])
            expected=dict(wallet_id=wallet_id,recipient=recipient,amount=amount,fee=fee,change=change)
            if any(intent.get(k)!=v for k,v in expected.items()) or summary['outpoint']!=outpoint:
                raise ValueError('request identifier reused with different payment intent')
            if funding_tx is not None and (type(funding_tx) is not bytes or funding_tx.hex()!=intent['funding']):
                raise ValueError('retry funding transaction differs')
            return self._record(db,request_id)

    def prepare_payment(self, wallet_id, role, index, *, funding_tx, vout, recipient, amount, fee, request_id, change=True, expected_outpoint=None):
        from . import payment as pay
        _request(request_id); _role(role); _index(index)
        pay.sats(amount,positive=True); pay.sats(fee)
        if type(change) is not bool: raise ValueError('change must be a boolean')
        fund=pay.parse_transaction(funding_tx)
        if type(vout) is not int or not 0 <= vout < len(fund['outputs']): raise ValueError('funding output missing')
        outpoint=fund['txid']+':'+str(vout)
        if expected_outpoint is not None and expected_outpoint!=outpoint: raise ValueError('funding bytes differ from selected outpoint')
        intent=_json(dict(wallet_id=wallet_id,role=role,index=index,funding=funding_tx.hex(),vout=vout,recipient=recipient,amount=amount,fee=fee,change=change))
        with self._db(write=True) as db:
            prior=db.execute('SELECT intent FROM payments WHERE request=?',(request_id,)).fetchone()
            if prior:
                if prior[0]!=intent: raise ValueError('request identifier reused with different payment intent')
                return self._record(db,request_id)
            detail=self._detail(db,wallet_id)
            if detail['allocation_disabled'] and not detail['discovery_only']: raise ValueError('restored accounts cannot prepare new payments')
            source=pay.vault(detail,role,index)
            if source['state']=='quarantined' and not detail['discovery_only']: raise ValueError('quarantined vault cannot prepare a payment')
            idx=int(index).to_bytes(8,'big')
            if db.execute('SELECT 1 FROM payments WHERE wallet=? AND role=? AND idx=?',(wallet_id,role,idx)).fetchone():
                raise ValueError('vault already has a permanent payment intent, regardless of outpoint')
            remaining=fund['outputs'][vout][0]-amount-fee; pay.sats(remaining)
            target=None
            if detail['discovery_only'] and remaining:
                raise ValueError('discovery-only request must sweep without allocating ambiguous change')
            self._retire(db,wallet_id,role,index)
            if remaining:
                if not change: raise ValueError('remaining value requires fresh PQSB change')
                allocation_id='payment-change-'+hashlib.sha256(request_id.encode()).hexdigest()
                if db.execute('SELECT 1 FROM allocations WHERE request=?',(allocation_id,)).fetchone():
                    raise ValueError('change reservation identifier already exists without this payment')
                target=self._allocate(db,wallet_id,'change',allocation_id)
                detail=self._detail(db,wallet_id)
            raw=pay.build_payment(detail,role,index,funding_tx,vout,recipient,amount,fee,target)
            checked=pay.inspect_request(raw,detail)
            summary=dict(request_id=request_id,wallet_id=wallet_id,role=role,index=index,outpoint=outpoint,recipient=recipient,
                         amount=amount,fee=fee,change=dict(role='change',index=target['index'],amount=remaining) if target else None,
                         binding=checked['binding'],kind='payment')
            db.execute('INSERT INTO payments(request,wallet,role,idx,intent,summary,original,state) VALUES(?,?,?,?,?,?,?,?)',
                       (request_id,wallet_id,role,idx,intent,_json(summary),raw,'prepared'))
            self._retire(db,wallet_id,role,index)
            return self._record(db,request_id)

    def _request_bytes(self, request_id, table):
        with self._db(write=True) as db:
            row=db.execute(f'SELECT original,state FROM {table} WHERE request=?',(_request(request_id),)).fetchone()
            if row is None: raise ValueError('unknown selected request')
            if row['state']=='cancelled': raise ValueError('request was cancelled; its vault remains reserved')
            if row['state']=='prepared': db.execute(f"UPDATE {table} SET state='awaiting-signature' WHERE request=?",(request_id,))
            return bytes(row['original'])

    def payment_request(self, request_id): return self._request_bytes(request_id,'payments')

    def _accept(self, request_id, payload, kind, verifier, table):
        from . import payment, funding
        with self._db() as db:
            row=db.execute(f'SELECT original,state FROM {table} WHERE request=?',(_request(request_id),)).fetchone()
            if row is None or row['state']=='cancelled': raise ValueError('unknown or cancelled selected request')
            original=bytes(row['original'])
        result=(payment if table=='payments' else funding).reconcile(original,payload,kind,verifier=verifier)
        with self._db(write=True) as db:
            row=db.execute(f'SELECT * FROM {table} WHERE request=?',(request_id,)).fetchone()
            if row['state']=='cancelled': raise ValueError('request cancelled while verifying')
            if not result['verified']:
                # Unverified input cannot poison a legitimate later result.
                return dict(self._record(db,request_id,table),verification_required=True)
            if row['verified'] and row['result_raw'] is not None and bytes(row['result_raw'])!=result['raw']:
                raise ValueError('selected vault already has a different authorized result')
            if not row['verified']:
                db.execute(f'UPDATE {table} SET state=?,verified=1,txid=?,result_raw=?,result_psbt=? WHERE request=?',
                           ('authorized',result['txid'],result['raw'],result['psbt'],request_id))
            return self._record(db,request_id,table)

    def accept_result(self, request_id, payload, kind='P', verifier=None): return self._accept(request_id,payload,kind,verifier,'payments')

    def _result_bytes(self, request_id, table, kind='T'):
        if kind not in ('P','T'): raise ValueError('result kind must be P or T')
        with self._db() as db:
            row=db.execute(f'SELECT verified,result_raw,result_psbt FROM {table} WHERE request=?',(_request(request_id),)).fetchone()
            if row is None or not row['verified'] or row['result_raw'] is None: raise ValueError('selected result is not independently verified')
            return bytes(row['result_raw' if kind=='T' else 'result_psbt'])

    def payment_result(self, request_id, kind='T'): return self._result_bytes(request_id,'payments',kind)

    def _reverify(self, request_id, verifier, table):
        if verifier is None: raise ValueError('independent consensus verifier required')
        with self._db() as db:
            row=db.execute(f'SELECT result_psbt FROM {table} WHERE request=?',(_request(request_id),)).fetchone()
            if row is None or row[0] is None: raise ValueError('no saved signed result')
            payload=bytes(row[0])
        return self._accept(request_id,payload,'P',verifier,table)

    def reverify_saved_result(self, request_id, verifier): return self._reverify(request_id,verifier,'payments')
    def reverify_saved_funding(self, request_id, verifier): return self._reverify(request_id,verifier,'fundings')

    def _mark(self, request_id, state, txid, table, blockhash=None):
        if type(state) is not str or state not in ('authorized','broadcast','confirmed','conflicted'):
            raise ValueError('invalid request state transition')
        transitions={'authorized':{'broadcast','confirmed','conflicted'},'broadcast':{'authorized','confirmed','conflicted'},
                     'confirmed':{'authorized','broadcast','conflicted'},'conflicted':{'authorized','broadcast','confirmed'}}
        with self._db(write=True) as db:
            row=db.execute(f'SELECT * FROM {table} WHERE request=?',(_request(request_id),)).fetchone()
            if row is None or not row['verified'] or txid!=row['txid']: raise ValueError('verified matching transaction required')
            if state!=row['state'] and state not in transitions.get(row['state'],set()): raise ValueError('invalid request state transition')
            summary=json.loads(row['summary']); summary.pop('blockhash',None)
            if blockhash is not None:
                public._hex(blockhash,32,'blockhash'); summary['blockhash']=blockhash
            db.execute(f'UPDATE {table} SET state=?,summary=? WHERE request=?',(state,_json(summary),request_id))
            return self._record(db,request_id,table)

    def mark_payment(self, request_id, state, txid=None, blockhash=None): return self._mark(request_id,state,txid,'payments',blockhash)

    def _cancel(self, request_id, table):
        with self._db(write=True) as db:
            value=self._record(db,request_id,table)
            if value['state'] not in ('prepared','awaiting-signature','cancelled'): raise ValueError('authorized results cannot be cancelled')
            db.execute(f"UPDATE {table} SET state='cancelled' WHERE request=?",(request_id,))
            return self._record(db,request_id,table)

    def cancel_payment(self, request_id): return self._cancel(request_id,'payments')

    def prepare_funding(self, wallet_id, role, index, *, template_psbt, previous_txs, amount, fee, external_change_address, request_id):
        from . import funding
        _request(request_id); _role(role); _index(index)
        if type(template_psbt) is not bytes or type(previous_txs) not in (list,tuple) or any(type(v) is not bytes for v in previous_txs):
            raise ValueError('binary template and previous transaction list required')
        intent=_json(dict(wallet_id=wallet_id,role=role,index=index,template=template_psbt.hex(),previous=[r.hex() for r in previous_txs],
                         amount=amount,fee=fee,external_change_address=external_change_address))
        with self._db(write=True) as db:
            prior=db.execute('SELECT intent FROM fundings WHERE request=?',(request_id,)).fetchone()
            if prior:
                if prior[0]!=intent: raise ValueError('funding identifier reused with different intent')
                return self._record(db,request_id,'fundings')
            detail=self._detail(db,wallet_id)
            if detail['allocation_disabled']: raise ValueError('restored account cannot prepare funding')
            idx=int(index).to_bytes(8,'big')
            if db.execute('SELECT 1 FROM fundings WHERE wallet=? AND role=? AND idx=?',(wallet_id,role,idx)).fetchone(): raise ValueError('vault already has a funding intent')
            selected=next((v for v in detail['vaults'] if (v['role'],v['index'])==(role,index)),None)
            if selected is None or selected['state']!='available' or db.execute('SELECT 1 FROM payments WHERE wallet=? AND role=? AND idx=?',(wallet_id,role,idx)).fetchone():
                raise ValueError('vault unavailable for new external funding')
            assigned=db.execute('SELECT request FROM allocations WHERE wallet=? AND role=? AND idx=?',(wallet_id,role,idx)).fetchone()
            if assigned and assigned[0].startswith('payment-change-'): raise ValueError('vault is reserved as payment change')
            raw=funding.build_funding(template_psbt,previous_txs,detail,role,index,amount,fee,external_change_address)
            summary=dict(request_id=request_id,wallet_id=wallet_id,role=role,index=index,outpoint=None,recipient=None,
                         amount=amount,fee=fee,change=dict(address=external_change_address),kind='funding')
            db.execute('INSERT INTO fundings(request,wallet,role,idx,intent,summary,original,state) VALUES(?,?,?,?,?,?,?,?)',
                       (request_id,wallet_id,role,idx,intent,_json(summary),raw,'prepared'))
            self._retire(db,wallet_id,role,index)
            return self._record(db,request_id,'fundings')

    def funding(self, request_id):
        with self._db() as db: return self._record(db,request_id,'fundings')
    def fundings(self, wallet_id):
        with self._db() as db:
            self._detail(db,wallet_id)
            return [self._record(db,r[0],'fundings') for r in db.execute('SELECT request FROM fundings WHERE wallet=? ORDER BY request',(wallet_id,)).fetchall()]
    def funding_request(self, request_id): return self._request_bytes(request_id,'fundings')
    def accept_funding_result(self, request_id, payload, kind='P', verifier=None): return self._accept(request_id,payload,kind,verifier,'fundings')
    def funding_result(self, request_id, kind='T'): return self._result_bytes(request_id,'fundings',kind)
    def mark_funding(self, request_id, state, txid=None, blockhash=None): return self._mark(request_id,state,txid,'fundings',blockhash)
    def cancel_funding(self, request_id): return self._cancel(request_id,'fundings')

    def _restore_requests(self, db, entry):
        from . import payment, funding
        wallet=self._detail(db,entry['wallet_id'])
        for table in ('payments','fundings'):
            for saved in entry[table]:
                summary=saved['summary']; intent=saved['intent']; ident=saved['request_id']
                if summary.get('wallet_id')!=entry['wallet_id'] or summary.get('request_id')!=ident:
                    raise ValueError('backup request wallet mismatch')
                role,index=summary.get('role'),summary.get('index'); _role(role); _index(index)
                selected=payment.vault(wallet,role,index)
                raw=bytes.fromhex(saved['original_hex'])
                if table=='payments':
                    checked=payment.inspect_request(raw,wallet)
                    if checked['coordinates']!=payment.coordinates(wallet,selected): raise ValueError('backup input coordinate mismatch')
                    _exact(intent,('wallet_id','role','index','funding','vout','recipient','amount','fee','change'))
                    if (intent['wallet_id'],intent['role'],intent['index'])!=(entry['wallet_id'],role,index) or type(intent['change']) is not bool:
                        raise ValueError('backup payment intent coordinate mismatch')
                    target=None if checked['change'] is None else payment.vault(wallet,'change',str(int.from_bytes(checked['change'][39:],'big')))
                    if target is not None and not intent['change']: raise ValueError('backup change intent mismatch')
                    rebuilt=payment.build_payment(wallet,role,index,bytes.fromhex(intent['funding']),intent['vout'],
                        intent['recipient'],intent['amount'],intent['fee'],target)
                    if rebuilt!=raw: raise ValueError('backup payment intent mismatch')
                    expected=dict(request_id=ident,wallet_id=entry['wallet_id'],role=role,index=index,
                        outpoint=checked['tx']['inputs'][0]['prevout'][:32][::-1].hex()+':'+str(intent['vout']),
                        recipient=intent['recipient'],amount=intent['amount'],fee=intent['fee'],
                        change=dict(role='change',index=target['index'],amount=checked['tx']['outputs'][1][0]) if target else None,
                        binding=checked['binding'],kind='payment')
                else:
                    _exact(intent,('wallet_id','role','index','template','previous','amount','fee','external_change_address'))
                    if (intent['wallet_id'],intent['role'],intent['index'])!=(entry['wallet_id'],role,index): raise ValueError('backup funding coordinate mismatch')
                    if wallet['construction']!='legacy': raise ValueError('invalid restored funding construction')
                    parsed=payment.PSBT.parse(raw); tx=payment.parse_tx(parsed.global_map[b'\0'])
                    if not tx['outputs'] or tx['outputs'][0][1]!=bytes.fromhex(selected['script_pubkey']):
                        raise ValueError('backup funding target mismatch')
                    # Rebuild from saved public intent, including all prevtx hashes.
                    rebuilt=funding.build_funding(bytes.fromhex(intent['template']),[bytes.fromhex(r) for r in intent['previous']],
                        wallet,role,index,intent['amount'],intent['fee'],intent['external_change_address'])
                    if rebuilt!=raw: raise ValueError('backup funding intent mismatch')
                    expected=dict(request_id=ident,wallet_id=entry['wallet_id'],role=role,index=index,outpoint=None,recipient=None,
                        amount=intent['amount'],fee=intent['fee'],change=dict(address=intent['external_change_address']),kind='funding')
                if any(summary.get(k)!=v for k,v in expected.items()) or set(summary)-set(expected)-{'blockhash'}:
                    raise ValueError('backup request summary differs from approved bytes')
                summary=expected # Chain observations are not authorization evidence after restore.
                if saved['result_raw_hex'] is not None or saved['result_psbt_hex'] is not None:
                    if saved['result_raw_hex'] is None or saved['result_psbt_hex'] is None: raise ValueError('incomplete saved result')
                    checked_result=(payment if table=='payments' else funding).reconcile(raw,bytes.fromhex(saved['result_psbt_hex']),'P')
                    if checked_result['raw'].hex()!=saved['result_raw_hex']: raise ValueError('backup signed result mismatch')
                old=db.execute(f'SELECT * FROM {table} WHERE request=?',(ident,)).fetchone()
                owner=db.execute(f'SELECT request FROM {table} WHERE wallet=? AND role=? AND idx=?',
                                 (entry['wallet_id'],role,int(index).to_bytes(8,'big'))).fetchone()
                if old and (bytes(old['original'])!=raw or old['wallet']!=entry['wallet_id']) or owner and owner[0]!=ident:
                    raise ValueError('backup request conflicts with durable intent')
                if not old:
                    db.execute(f'INSERT INTO {table}(request,wallet,role,idx,intent,summary,original,state,result_raw,result_psbt) VALUES(?,?,?,?,?,?,?,?,?,?)',
                        (ident,entry['wallet_id'],role,int(index).to_bytes(8,'big'),_json(intent),_json(summary),raw,
                         'cancelled' if saved['state']=='cancelled' else 'awaiting-signature',
                         bytes.fromhex(saved['result_raw_hex']) if saved['result_raw_hex'] else None,
                         bytes.fromhex(saved['result_psbt_hex']) if saved['result_psbt_hex'] else None))
                # Existing trusted records are never regressed by an older backup.
                self._retire(db,entry['wallet_id'],role,index)

    def backup(self):
        with self._db() as db:
            wallets = []
            for row in db.execute('SELECT id,label FROM wallets ORDER BY id').fetchall():
                wid = row['id']
                wallets.append(dict(wallet_id=wid, label=row['label'],
                    batches=[json.loads(b[0]) for b in db.execute('SELECT body FROM batches WHERE wallet=? ORDER BY digest', (wid,))],
                    floors={r['role']: r['value'] for r in db.execute('SELECT * FROM floors WHERE wallet=?', (wid,))},
                    retired=[dict(role=v['role'], index=str(int.from_bytes(v['idx'], 'big'))) for v in db.execute("SELECT role,idx FROM vaults WHERE wallet=? AND state!='available' ORDER BY role,idx", (wid,))],
                    allocations=[dict(request_id=a['request'], role=a['role'], index=str(int.from_bytes(a['idx'], 'big'))) for a in db.execute('SELECT * FROM allocations WHERE wallet=? ORDER BY request', (wid,))]))
                for table in ('payments','fundings'):
                    wallets[-1][table]=[dict(request_id=r['request'],intent=json.loads(r['intent']),summary=json.loads(r['summary']),
                        original_hex=bytes(r['original']).hex(),state=r['state'],result_raw_hex=bytes(r['result_raw']).hex() if r['result_raw'] is not None else None,
                        result_psbt_hex=bytes(r['result_psbt']).hex() if r['result_psbt'] is not None else None)
                        for r in db.execute(f'SELECT * FROM {table} WHERE wallet=? ORDER BY request',(wid,))]
            raw = _json(dict(format=BACKUP_FORMAT, version=2, wallets=wallets)).encode()
        if len(raw) > MAX_BACKUP_BYTES:
            raise ValueError('backup exceeds 32 MiB')
        return raw

    def restore(self, raw):
        if type(raw) not in (bytes, str) or len(raw) > MAX_BACKUP_BYTES:
            raise ValueError('backup must be UTF-8 JSON of at most 32 MiB')
        try:
            encoded = raw.encode() if isinstance(raw, str) else raw
            if len(encoded) > MAX_BACKUP_BYTES:
                raise ValueError('backup exceeds 32 MiB')
            data = json.loads(encoded.decode('utf-8'), object_pairs_hook=public._pairs, parse_constant=public._constant)
        except (UnicodeError, RecursionError) as exc:
            raise ValueError('invalid backup encoding or nesting') from exc
        _exact(data, ('format', 'version', 'wallets'))
        if data['format'] != BACKUP_FORMAT or type(data['version']) is not int or data['version'] not in (1,2) or type(data['wallets']) is not list:
            raise ValueError('unsupported public backup')
        seen = set()
        # Validate all public batches before opening the mutation transaction.
        for entry in data['wallets']:
            _exact(entry, ('wallet_id', 'label', 'batches', 'floors', 'retired', 'allocations') + (('payments','fundings') if data['version']==2 else ()))
            if data['version']==1:
                entry.update(payments=[],fundings=[])
            for table in ('payments','fundings'):
                if type(entry[table]) is not list: raise ValueError('invalid backup requests')
                for request in entry[table]:
                    _exact(request,('request_id','intent','summary','original_hex','state','result_raw_hex','result_psbt_hex'))
                    _request(request['request_id'])
                    if type(request['intent']) is not dict or type(request['summary']) is not dict: raise ValueError('invalid request backup')
                    if request['state'] not in ('prepared','awaiting-signature','authorized','broadcast','confirmed','conflicted','cancelled'): raise ValueError('invalid request state')
                    for field in ('original_hex','result_raw_hex','result_psbt_hex'):
                        value=request[field]
                        if value is None and field!='original_hex': continue
                        if type(value) is not str or len(value)>1024000 or not re.fullmatch('(?:[0-9a-f]{2})+',value): raise ValueError('invalid request binary backup')
            public._hex(entry['wallet_id'], 32, 'wallet_id')
            if entry['wallet_id'] in seen:
                raise ValueError('duplicate backup wallet')
            seen.add(entry['wallet_id']); _label(entry['label'])
            if type(entry['batches']) is not list or not entry['batches']:
                raise ValueError('backup wallet needs public batches')
            entry['batches'] = [public.parse_public(public.encode_public(b)) for b in entry['batches']]
            if any(b['wallet_id'] != entry['wallet_id'] for b in entry['batches']):
                raise ValueError('backup wallet mismatch')
            _exact(entry['floors'], ('receive', 'change'))
            for value in entry['floors'].values():
                _index(value, floor=True)
            for field in ('retired', 'allocations'):
                if type(entry[field]) is not list:
                    raise ValueError('invalid backup state list')
                unique = set()
                for item in entry[field]:
                    _exact(item, ('role', 'index', 'request_id') if field == 'allocations' else ('role', 'index'))
                    _role(item['role']); _index(item['index'])
                    coordinate = (item['role'], item['index'])
                    if coordinate in unique:
                        raise ValueError('duplicate backup coordinate')
                    unique.add(coordinate)
                    if field == 'allocations':
                        _request(item['request_id'])
        with self._db(write=True) as db:
            for entry in data['wallets']:
                wid = entry['wallet_id']
                for batch in entry['batches']:
                    self._import(db, batch, entry['label'])
                self._restore_requests(db, entry)
                account = _account_namespace(entry['batches'][0])
                db.execute('INSERT OR IGNORE INTO blocked_accounts VALUES(?)', (account,))
                db.execute("UPDATE vaults SET state='quarantined' WHERE state='available' AND wallet IN (SELECT id FROM wallets WHERE account=?)", (account,))
                for item in entry['retired'] + entry['allocations']:
                    idx = int(item['index']).to_bytes(8, 'big')
                    vault = db.execute('SELECT * FROM vaults WHERE wallet=? AND role=? AND idx=?', (wid, item['role'], idx)).fetchone()
                    if vault is None:
                        raise ValueError('backup state references unknown vault')
                    if 'request_id' in item:
                        response = dict(json.loads(vault['funding']), wallet_id=wid, request_id=item['request_id'])
                        old = db.execute('SELECT response FROM allocations WHERE request=?', (item['request_id'],)).fetchone()
                        assigned = db.execute('SELECT request FROM allocations WHERE wallet=? AND role=? AND idx=?', (wid, item['role'], idx)).fetchone()
                        if old and old[0] != _json(response) or assigned and assigned[0] != item['request_id']:
                            raise ValueError('backup allocation conflict')
                        db.execute('INSERT OR IGNORE INTO allocations VALUES(?,?,?,?,?)', (item['request_id'], wid, item['role'], idx, _json(response)))
                for role in ('receive', 'change'):
                    current = int(db.execute('SELECT value FROM floors WHERE wallet=? AND role=?', (wid, role)).fetchone()[0])
                    observed = [int(v['index']) + 1 for v in entry['retired'] + entry['allocations'] if v['role'] == role]
                    floor = max(current, int(entry['floors'][role]), *observed)
                    db.execute('UPDATE floors SET value=? WHERE wallet=? AND role=?', (str(floor), wid, role))
            result = dict(wallets=len(seen), allocation_disabled=sorted(seen))
        return result
