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
'''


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
            if version not in (0, 1):
                raise ValueError('unsupported watch database version')
            for statement in _SCHEMA.split(';'):
                if statement.strip():
                    db.execute(statement)
            db.execute('PRAGMA user_version=1')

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
        return result

    def wallets(self):
        with self._db() as db:
            return [self._detail(db, row[0]) for row in db.execute('SELECT id FROM wallets ORDER BY id').fetchall()]

    def wallet(self, wallet_id):
        with self._db() as db:
            return self._detail(db, wallet_id)

    def snapshot(self, wallet_id):
        return self.wallet(wallet_id)

    def _import(self, db, batch, label):
        wallet_id = batch['wallet_id']
        metadata = _json({key: batch[key] for key in _META})
        existing = db.execute('SELECT metadata FROM wallets WHERE id=?', (wallet_id,)).fetchone()
        if existing and existing[0] != metadata:
            raise ValueError('wallet metadata conflict')
        if not existing:
            db.execute('INSERT INTO wallets(id,metadata,label,account) VALUES(?,?,?,?)', (wallet_id, metadata, label, batch['account']))
            for role in ('receive', 'change'):
                db.execute('INSERT INTO floors VALUES(?,?,?)', (wallet_id, role, '0'))
        disabled = db.execute('SELECT 1 FROM blocked_accounts WHERE account=?', (batch['account'],)).fetchone() is not None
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

    def import_batch(self, raw, label=''):
        batch = public.parse_public(raw)
        label = _label(label)
        with self._db(write=True) as db:
            wallet_id = self._import(db, batch, label)
            result = self._detail(db, wallet_id)
        return result

    def allocate(self, wallet_id, role, request_id):
        _role(role); _request(request_id)
        with self._db(write=True) as db:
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

    def rename(self, wallet_id, label):
        label = _label(label)
        with self._db(write=True) as db:
            self._detail(db, wallet_id)
            db.execute('UPDATE wallets SET label=? WHERE id=?', (label, wallet_id))
            result = self._detail(db, wallet_id)
        return result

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
                db.execute('INSERT OR REPLACE INTO observations VALUES(?,?,?)', (wallet_id, generation, body))
        return matched

    def clear_observation(self, wallet_id):
        with self._db(write=True) as db:
            self._detail(db, wallet_id)
            db.execute('DELETE FROM observations WHERE wallet=?', (wallet_id,))
            db.execute('UPDATE wallets SET generation=generation+1 WHERE id=?', (wallet_id,))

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
            raw = _json(dict(format=BACKUP_FORMAT, version=1, wallets=wallets)).encode()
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
        if data['format'] != BACKUP_FORMAT or type(data['version']) is not int or data['version'] != 1 or type(data['wallets']) is not list:
            raise ValueError('unsupported public backup')
        seen = set()
        # Validate all public batches before opening the mutation transaction.
        for entry in data['wallets']:
            _exact(entry, ('wallet_id', 'label', 'batches', 'floors', 'retired', 'allocations'))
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
                account = entry['batches'][0]['account']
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
