"""Public-only payment construction and selected-request result verification.

No key generation, scalar import, signing, solver, wallet RPC or implicit network
calls. A configured external consensus verifier is mandatory for verification.
"""
import hashlib
from pathlib import Path
import subprocess

from . import public
from .parameters import NETWORKS, CONSTRUCTIONS, ROLES
from .psbt import PSBT, Reader, compact, proprietary, proprietary_parts, key_type
from ..tx import script_of_address

MAX_MONEY = 21_000_000 * 100_000_000
MAX_REQUEST = 32768
POLICY = bytes.fromhex('1dcd65003dcd64ff80000000fffffffd')
LOCKTIME_MIN, LOCKTIME_MAX = 500000000, 1036870911
SEQUENCE_MIN, SEQUENCE_MAX = 0x80000000, 0xfffffffd


def sats(value, *, positive=False):
    if type(value) is not int or not (1 if positive else 0) <= value <= MAX_MONEY:
        raise ValueError('amount must be integer satoshis within the money range')
    return value


def dsha(raw):
    return hashlib.sha256(hashlib.sha256(raw).digest()).digest()


def address_script(address, network):
    if network not in NETWORKS or type(address) is not str or not 14 <= len(address) <= 90:
        raise ValueError('invalid recipient address or network')
    hrp = 'bc1' if network == 'main' else 'bcrt1'
    try:
        if address.lower().startswith(hrp):
            if address != address.lower() and address != address.upper():
                raise ValueError('mixed-case witness address')
        else:
            alphabet = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'
            number = 0
            for char in address:
                number = number * 58 + alphabet.index(char)
            raw = number.to_bytes((number.bit_length()+7)//8, 'big')
            raw = bytes(len(address)-len(address.lstrip('1'))) + raw
            if len(raw) != 25:
                raise ValueError('noncanonical base58 address')
        script = script_of_address(address, network)
        recipient_kind(script)
        return script
    except (ValueError, IndexError, OverflowError, KeyError):
        raise ValueError('invalid address checksum, network, or recipient type') from None


def recipient_kind(script):
    if len(script) == 25 and script[:3] == b'\x76\xa9\x14' and script[-2:] == b'\x88\xac': return 'p2pkh'
    if len(script) == 23 and script[:2] == b'\xa9\x14' and script[-1:] == b'\x87': return 'p2sh'
    if len(script) == 22 and script[:2] == b'\x00\x14': return 'p2wpkh'
    if len(script) == 34 and script[:2] == b'\x00\x20': return 'p2wsh'
    if len(script) == 34 and script[:2] == b'\x51\x20': return 'p2tr'
    raise ValueError('unsupported recipient script')


def parse_tx(raw):
    """Strict bounded transaction parser; txid excludes witness serialization."""
    reader = Reader(raw)
    version = int.from_bytes(reader.take(4), 'little')
    witness = raw[reader.at:reader.at+2] == b'\x00\x01'
    if witness: reader.take(2)
    count = reader.number()
    if not 1 <= count <= 256: raise ValueError('invalid transaction input count')
    inputs, seen = [], set()
    for _ in range(count):
        prevout = reader.take(36)
        if prevout in seen: raise ValueError('duplicate transaction input')
        seen.add(prevout)
        inputs.append(dict(prevout=prevout, script_sig=reader.blob(10000),
                           sequence=int.from_bytes(reader.take(4),'little'), witness=[]))
    count = reader.number()
    if not 1 <= count <= 256: raise ValueError('invalid transaction output count')
    outputs = [(sats(int.from_bytes(reader.take(8),'little')), reader.blob(10000)) for _ in range(count)]
    sats(sum(value for value, _ in outputs))
    if witness:
        for item in inputs:
            count = reader.number()
            if count > 1000: raise ValueError('witness count exceeds limit')
            item['witness'] = [reader.blob(10000) for _ in range(count)]
        if not any(item['witness'] for item in inputs): raise ValueError('superfluous witness encoding')
    locktime = int.from_bytes(reader.take(4),'little'); reader.end()
    tx = dict(version=version, inputs=inputs, outputs=outputs, locktime=locktime)
    if serialize_tx(tx) != raw: raise ValueError('noncanonical transaction')
    return tx


def serialize_tx(tx, *, unsigned=False, no_witness=False):
    witness = not unsigned and not no_witness and any(i['witness'] for i in tx['inputs'])
    parts = [tx['version'].to_bytes(4,'little'), b'\x00\x01' if witness else b'', compact(len(tx['inputs']))]
    for item in tx['inputs']:
        script = b'' if unsigned else item['script_sig']
        parts.extend((item['prevout'], compact(len(script)), script, item['sequence'].to_bytes(4,'little')))
    parts.append(compact(len(tx['outputs'])))
    for amount, script in tx['outputs']:
        parts.extend((sats(amount).to_bytes(8,'little'), compact(len(script)), script))
    if witness:
        for item in tx['inputs']:
            parts.append(compact(len(item['witness'])))
            for value in item['witness']: parts.extend((compact(len(value)), value))
    parts.append(tx['locktime'].to_bytes(4,'little'))
    return b''.join(parts)


def txid(raw):
    return dsha(serialize_tx(parse_tx(raw), no_witness=True))[::-1].hex()


def coordinates(wallet, vault):
    return (public.derivation_version(wallet['derivation_version']).to_bytes(2,'big') + bytes((NETWORKS[wallet['network']], CONSTRUCTIONS[wallet['construction']]))
            + wallet['profile'].to_bytes(2,'big') + bytes.fromhex(wallet['account'])
            + bytes((ROLES[vault['role']],)) + int(vault['index']).to_bytes(8,'big'))


def vault(wallet, role, index):
    if role not in ROLES or type(index) is not str or not index.isascii() or not index.isdecimal() or str(int(index)) != index:
        raise ValueError('invalid vault coordinate')
    for entry in wallet['vaults']:
        if (entry['role'], entry['index']) == (role,index):
            # Reconstruct from public commitments, never trust cached script data.
            batch = {k:wallet[k] for k in ('version','derivation_version','network','construction','profile','account','wallet_tag','wallet_id')}
            if wallet['derivation_version']==2: batch['purpose']='discovery'
            batch.update(format=public.FORMAT, vaults=[{k:entry[k] for k in ('role','index','cosigner','scalar_commitments','auxiliary_commitments')}])
            return dict(entry, **public.reconstruct_public(batch)[0])
    raise ValueError('unknown public vault')


def binding(psbt):
    maps = dict(psbt.global_map); maps.pop(proprietary(2), None)
    version = maps.get(proprietary(1))
    if version not in (b'\0\1', b'\0\2'): raise ValueError('unsupported request version')
    return hashlib.sha256(b'COLDCARD-PQSB/REQUEST\0'+version+PSBT(maps,psbt.inputs,psbt.outputs).serialize()).digest()


def _scope(mapping, allowed, forbidden, own):
    fields = {}
    for key in mapping:
        kind, data = key_type(key)
        if kind in forbidden or kind in allowed and data: raise ValueError('unsupported PSBT standard field')
        if kind == 252:
            prefix, subtype, extra = proprietary_parts(key)
            if prefix == b'COLDCARD-PQSB':
                if extra or subtype not in own: raise ValueError('unsupported PQSB metadata')
                fields[subtype] = mapping[key]
    return fields


def inspect_request(raw, wallet=None):
    if type(raw) is not bytes or len(raw) > MAX_REQUEST: raise ValueError('device request exceeds 32768 bytes')
    p = PSBT.parse(raw); tx = parse_tx(p.global_map[b'\x00'])
    if len(tx['inputs']) != 1 or len(tx['outputs']) not in (1,2) or tx['version'] != 2 or tx['locktime'] != LOCKTIME_MIN or tx['inputs'][0]['sequence'] != SEQUENCE_MIN:
        raise ValueError('unsupported PQSB transaction shape or nonce origin')
    fields = _scope(p.global_map, (0,251), (1,2,3,4,5,6), (1,2,3,4,5))
    if set(fields) != {1,2,3,4,5} or fields[1] not in (b'\0\1',b'\0\2') or fields[3] != POLICY or fields[5] != b'\0' or len(fields[4]) != 32 or fields[2] != binding(p):
        raise ValueError('invalid request metadata or binding')
    fields_in = _scope(p.inputs[0], (0,1,3,5), tuple(n for n in range(25) if n not in (0,1,3,5)), (1,))
    if set(fields_in) != {1} or len(fields_in[1]) != 47 or p.inputs[0].get(b'\x03') != b'\1\0\0\0' or b'\0' not in p.inputs[0]:
        raise ValueError('invalid input metadata')
    coord = fields_in[1]
    if coord[:2] != fields[1] or coord[2] not in NETWORKS.values() or coord[3] not in CONSTRUCTIONS.values() or coord[38] not in ROLES.values():
        raise ValueError('unsupported coordinates')
    if coord[:2] == b'\0\2': public.account_index(coord[6:38].hex())
    profiles = public.SEGWIT if coord[3] == 0 else public.LEGACY
    if int.from_bytes(coord[4:6],'big') not in profiles: raise ValueError('unsupported profile')
    funding = parse_tx(p.inputs[0][b'\0']); selected = int.from_bytes(tx['inputs'][0]['prevout'][32:], 'little')
    if selected >= len(funding['outputs']) or dsha(serialize_tx(funding,no_witness=True)) != tx['inputs'][0]['prevout'][:32]:
        raise ValueError('funding transaction/outpoint mismatch')
    amount, script = funding['outputs'][selected]; sats(amount,positive=True)
    segwit = coord[3] == 0
    if segwit:
        code = p.inputs[0].get(b'\x05', b'')
        if not code or script != b'\0\x20'+hashlib.sha256(code).digest() or p.inputs[0].get(b'\x01') != amount.to_bytes(8,'little')+compact(len(script))+script:
            raise ValueError('witness funding metadata mismatch')
    elif b'\x01' in p.inputs[0] or b'\x05' in p.inputs[0]: raise ValueError('bare Legacy funding required')
    change, recipients = None, []
    for i, ((value, output), mapping) in enumerate(zip(tx['outputs'],p.outputs)):
        sats(value,positive=True)
        own = _scope(mapping, (), tuple(range(8)), (1,))
        if own:
            c = own[1]
            if change is not None or len(c) != 47 or c[:38] != coord[:38] or c[38] != 1 or c == coord:
                raise ValueError('invalid change coordinates')
            change = c
            if wallet is not None:
                expected = vault(wallet,'change',str(int.from_bytes(c[39:],'big')))
                if output != bytes.fromhex(expected['script_pubkey']): raise ValueError('fake change output')
        else:
            recipient_kind(output); recipients.append(i)
            if output == script: raise ValueError('input vault cannot receive its own payment')
    fee = amount-sum(v for v,_ in tx['outputs']); sats(fee)
    if len(recipients) != 1: raise ValueError('exactly one recipient is required')
    if wallet is not None:
        if wallet['wallet_id'] != fields[4].hex(): raise ValueError('wrong selected wallet')
        expected = vault(wallet, 'receive' if coord[38] == 0 else 'change', str(int.from_bytes(coord[39:],'big')))
        if coordinates(wallet,expected) != coord or bytes.fromhex(expected['script_pubkey']) != script:
            raise ValueError('input differs from imported public vault')
    return dict(psbt=p, tx=tx, binding=fields[2].hex(), wallet_id=fields[4].hex(), coordinates=coord,
                amount=amount, fee=fee, script=script, change=change, recipient_index=recipients[0])


def build_payment(wallet, role, index, funding_tx, vout, recipient, amount, fee, change_vault=None):
    source = vault(wallet,role,index); amount=sats(amount,positive=True); fee=sats(fee)
    if type(vout) is not int or not 0 <= vout < 256: raise ValueError('invalid funding output index')
    fund = parse_tx(funding_tx)
    if vout >= len(fund['outputs']): raise ValueError('funding output missing')
    available, script = fund['outputs'][vout]
    if script != bytes.fromhex(source['script_pubkey']): raise ValueError('funding script differs from selected public vault')
    change = available-amount-fee; sats(change)
    recipient_script = address_script(recipient,wallet['network'])
    if recipient_script == script: raise ValueError('input vault cannot receive its own payment')
    outputs, maps = [(amount,recipient_script)], [{}]
    if change:
        if change_vault is None: raise ValueError('fresh imported change vault required')
        target = vault(wallet,'change',change_vault['index'])
        if coordinates(wallet,target) == coordinates(wallet,source): raise ValueError('input and change vault coincide')
        outputs.append((change,bytes.fromhex(target['script_pubkey']))); maps.append({proprietary(1):coordinates(wallet,target)})
    elif change_vault is not None: raise ValueError('zero change must not allocate a vault')
    tx = dict(version=2,locktime=LOCKTIME_MIN,inputs=[dict(prevout=dsha(serialize_tx(fund,no_witness=True))+vout.to_bytes(4,'little'),
              script_sig=b'',witness=[],sequence=SEQUENCE_MIN)],outputs=outputs)
    global_map={b'\0':serialize_tx(tx),proprietary(1):wallet['derivation_version'].to_bytes(2,'big'),proprietary(3):POLICY,
                proprietary(4):bytes.fromhex(wallet['wallet_id']),proprietary(5):b'\0'}
    inp={b'\0':funding_tx,b'\x03':b'\1\0\0\0',proprietary(1):coordinates(wallet,source)}
    if wallet['construction']=='segwit-pins':
        inp[b'\x01']=available.to_bytes(8,'little')+compact(len(script))+script
        inp[b'\x05']=bytes.fromhex(source['script'])
    p=PSBT(global_map,[inp],maps); p.global_map[proprietary(2)]=binding(p)
    raw=p.serialize(); inspect_request(raw,wallet)
    return raw


def _witness(raw):
    r=Reader(raw); n=r.number()
    if not 1 <= n <= 100: raise ValueError('invalid final witness count')
    result=[r.blob(10000) for _ in range(n)]; r.end(); return result


def _nonce(original, final):
    if (final['version'] != original['version'] or len(final['inputs']) != 1 or final['outputs'] != original['outputs']
            or final['inputs'][0]['prevout'] != original['inputs'][0]['prevout']
            or not LOCKTIME_MIN <= final['locktime'] <= LOCKTIME_MAX
            or not SEQUENCE_MIN <= final['inputs'][0]['sequence'] <= SEQUENCE_MAX):
        raise ValueError('result changed approved transaction fields')


def reconcile(original, payload, kind, *, verifier=None):
    """Match ONLY the explicitly selected original. Returned identifier is not authority."""
    request=inspect_request(original); p=request['psbt']; segwit=request['coordinates'][3]==0
    final_key=b'\x08' if segwit else b'\x07'
    if kind=='P':
        returned=PSBT.parse(payload)
        if len(returned.inputs)!=1 or returned.global_map.get(proprietary(5))!=b'\x01' or final_key not in returned.inputs[0]:
            raise ValueError('result is not finalized for the selected construction')
        final=parse_tx(returned.global_map[b'\0']); _nonce(request['tx'],final)
        unlocking=returned.inputs[0][final_key]
        if not unlocking: raise ValueError('empty final unlocking')
        check=PSBT(dict(returned.global_map),[dict(m) for m in returned.inputs],[dict(m) for m in returned.outputs])
        check.global_map[b'\0']=p.global_map[b'\0']; check.global_map[proprietary(5)]=b'\0'; del check.inputs[0][final_key]
        if check.serialize()!=p.serialize(): raise ValueError('result changed or omitted original PSBT records')
        if segwit: final['inputs'][0]['witness']=_witness(unlocking)
        else: final['inputs'][0]['script_sig']=unlocking
        raw=serialize_tx(final)
        result_psbt=returned.serialize()
    elif kind=='T':
        final=parse_tx(payload); _nonce(request['tx'],final)
        item=final['inputs'][0]
        if segwit:
            if item['script_sig'] or not item['witness']: raise ValueError('invalid SegWit unlocking shape')
            unlocking=compact(len(item['witness']))+b''.join(compact(len(v))+v for v in item['witness'])
        else:
            if not item['script_sig'] or item['witness']: raise ValueError('invalid Legacy unlocking shape')
            unlocking=item['script_sig']
        out=PSBT(dict(p.global_map),[dict(m) for m in p.inputs],[dict(m) for m in p.outputs])
        out.global_map[b'\0']=serialize_tx(final,unsigned=True); out.global_map[proprietary(5)]=b'\1'; out.inputs[0][final_key]=unlocking
        raw=payload; result_psbt=out.serialize()
    else: raise ValueError('device results must have BBQr type P or T')
    verified = False
    if verifier is not None:
        verified = verifier(request['script'],request['amount'],raw) if callable(verifier) else verify_consensus(verifier,request['script'],request['amount'],raw)
        if verified is not True: raise ValueError('independent consensus verifier rejected transaction')
    return dict(raw=raw, psbt=result_psbt, txid=dsha(serialize_tx(final,no_witness=True))[::-1].hex(),
                binding=request['binding'], verified=verified)


def verify_consensus(executable, script, amount, raw, input_index=0):
    path=Path(executable)
    if not path.is_absolute() or not path.is_file(): raise ValueError('configure an absolute consensus verifier executable')
    try:
        checked=subprocess.run([str(path)],input=f'{script.hex()} {amount} {raw.hex()} {input_index}\n',text=True,
                               capture_output=True,timeout=30,check=True)
    except (OSError,subprocess.SubprocessError) as exc:
        raise ValueError('independent consensus verification failed') from exc
    if checked.stdout.strip()!='1': raise ValueError('independent consensus verifier rejected transaction')
    return True


class ConsensusVerifier:
    """Explicit local verifier capability; the executable receives public bytes only."""
    def __init__(self, path):
        self.path = str(Path(path).resolve())
        if not Path(self.path).is_file(): raise ValueError('consensus verifier executable missing')
    def __call__(self, script, amount, raw, input_index=0):
        return verify_consensus(self.path, script, amount, raw, input_index)


def parse_transaction(raw):
    """Return version/inputs/outputs/locktime plus display-order txid; no chain claim."""
    value = parse_tx(raw)
    return dict(value, txid=dsha(serialize_tx(value,no_witness=True))[::-1].hex())
