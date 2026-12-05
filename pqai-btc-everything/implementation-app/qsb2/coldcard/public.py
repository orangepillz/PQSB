"""Strict finite public-wallet batches. No secret generation or signing API.

Validation establishes internal consistency, not device ownership or fresh
allocation. Callers must keep allocation/history outside these immutable batches.
"""
import hashlib
import json
import re

from .. import ecc, legacy, legacy_four, p2wsh_pins, script, tx
from .parameters import CONSTRUCTIONS, LEGACY, NETWORKS, ROLES, SEGWIT, VERSION

MAX_BYTES = 2 * 1024 * 1024
MAX_VAULTS = 128
UINT64_MAX = (1 << 64) - 1
FORMAT = 'coldcard-pqsb-public'
_TOP = frozenset(('format', 'version', 'derivation_version', 'network',
                  'construction', 'profile', 'account', 'wallet_tag', 'wallet_id', 'vaults'))
_TOP_V2 = _TOP | {'purpose'}
_VAULT = frozenset(('role', 'index', 'cosigner', 'scalar_commitments',
                    'auxiliary_commitments'))


def _exact(value, keys, name):
    if type(value) is not dict or value.keys() != keys:
        raise ValueError(f'{name}: exact field set required')


def _hex(value, size, name):
    if type(value) is not str or len(value) != size * 2 or not re.fullmatch('[0-9a-f]+', value):
        raise ValueError(f'{name}: expected {size} bytes of lowercase hexadecimal')
    return bytes.fromhex(value)


def _profile(network, construction, profile):
    if type(network) is not str or network not in NETWORKS:
        raise ValueError('unsupported network')
    if type(construction) is not str or construction not in CONSTRUCTIONS:
        raise ValueError('unsupported construction')
    levels = SEGWIT if construction == 'segwit-pins' else LEGACY
    if type(profile) is not int or profile not in levels:
        raise ValueError('unsupported profile')
    return levels[profile]


def derivation_version(value):
    if type(value) is not int or value not in (1, 2):
        raise ValueError('unsupported derivation version')
    return value


def account_index(account):
    value = _hex(account, 32, 'account')
    if value[:28] != bytes(28):
        raise ValueError('v2 account must be 28 zero bytes followed by uint32')
    return int.from_bytes(value[28:], 'big')


def wallet_identity(network, construction, profile, account, wallet_tag, version=VERSION):
    """Public consistency identifier; this hash is not a device signature."""
    _profile(network, construction, profile)
    derivation_version(version)
    if version == 2: account_index(account)
    account_bytes = _hex(account, 32, 'account')
    tag_bytes = _hex(wallet_tag, 32, 'wallet_tag')
    body = (b'COLDCARD-PQSB/WALLET\0' + version.to_bytes(2, 'big')
            + bytes((NETWORKS[network], CONSTRUCTIONS[construction]))
            + profile.to_bytes(2, 'big') + account_bytes + tag_bytes)
    return hashlib.sha256(body).hexdigest()


class _LegacyPublicLayout:
    """Only the upstream public layout methods, without constructing a Lock.

    These methods need lengths, counts, public key, commitments and public dummy
    signatures. No scalar, opening, cosigner secret or random source is present.
    """
    witness_labels = legacy_four.Lock.witness_labels
    _select_scalar = legacy_four.Lock._select_scalar
    _layout = legacy_four.Lock._layout
    build = legacy_four.Lock.build

    def __init__(self, profile, pubkey, scalar_commitments, auxiliary_commitments):
        self.D, self.t, self.K, self.Ns = LEGACY[profile]
        self.pub = pubkey
        self.scoms = scalar_commitments
        self.coms = auxiliary_commitments
        self.J = legacy.dummy_signatures(self.K)
        self.build()


def _vault(value, construction, profile):
    _exact(value, _VAULT, 'vault')
    role, index = value['role'], value['index']
    if type(role) is not str or role not in ROLES:
        raise ValueError('unsupported role')
    if (type(index) is not str or len(index) > 20
            or not re.fullmatch('0|[1-9][0-9]*', index)
            or int(index) > UINT64_MAX):
        raise ValueError('index must be a canonical decimal uint64 string')
    pubkey = _hex(value['cosigner'], 33, 'cosigner')
    if pubkey[0] not in (2, 3) or int.from_bytes(pubkey[1:], 'big') >= ecc.P:
        raise ValueError('invalid compressed cosigner point')
    try:
        point = ecc.decompress(pubkey)
    except (ValueError, AssertionError) as exc:
        raise ValueError('invalid compressed cosigner point') from exc
    if point is None or ecc.compress(point) != pubkey:
        raise ValueError('invalid compressed cosigner point')

    if construction == 'segwit-pins':
        lengths, count, pins = SEGWIT[profile]
        sizes, auxiliary_count = (count,), 0
    else:
        lengths, subsets, auxiliary_count, sizes = LEGACY[profile]
    vectors, auxiliary = value['scalar_commitments'], value['auxiliary_commitments']
    if type(vectors) is not list or len(vectors) != len(sizes):
        raise ValueError('wrong scalar vector count')
    scalar_bytes = []
    for vector, size in zip(vectors, sizes):
        if type(vector) is not list or len(vector) != size:
            raise ValueError('wrong scalar commitment count')
        scalar_bytes.append([_hex(item, 20, 'scalar commitment') for item in vector])
    if type(auxiliary) is not list or len(auxiliary) != auxiliary_count:
        raise ValueError('wrong auxiliary commitment count')
    auxiliary_bytes = [_hex(item, 20, 'auxiliary commitment') for item in auxiliary]
    commitments = [item for vector in scalar_bytes for item in vector] + auxiliary_bytes
    if len(set(commitments)) != len(commitments):
        raise ValueError('duplicate commitment')
    if construction == 'legacy' and any(script.is_strict_der(item) for item in commitments):
        raise ValueError('Legacy commitment must not be a strict DER signature')
    if construction == 'segwit-pins':
        code = p2wsh_pins.script_of(scalar_bytes[0], pubkey, lengths, pins)
    else:
        code = _LegacyPublicLayout(profile, pubkey, scalar_bytes, auxiliary_bytes).script
    if len(code) > script.MAX_SCRIPT or script.count_ops(code) > script.MAX_OPS:
        raise ValueError('lock exceeds consensus script limits')
    # Copy all containers so validation never lends mutable caller-owned state.
    clean = dict(role=role, index=index, cosigner=pubkey.hex(),
                 scalar_commitments=[[x.hex() for x in v] for v in scalar_bytes],
                 auxiliary_commitments=[x.hex() for x in auxiliary_bytes])
    return clean, code, commitments


def validate_public(batch):
    """Validate an in-memory batch and return an independent normalized copy."""
    if type(batch) is not dict: raise ValueError('batch object required')
    _exact(batch, _TOP_V2 if batch.get('version') == 2 else _TOP, 'batch')
    if batch['format'] != FORMAT or type(batch['format']) is not str:
        raise ValueError('unsupported public format')
    version = derivation_version(batch['derivation_version'])
    if type(batch['version']) is not int or batch['version'] != version:
        raise ValueError('public and derivation versions must match')
    if version == 2 and (type(batch['purpose']) is not str or batch['purpose'] not in ('allocated','discovery')):
        raise ValueError('v2 purpose must be allocated or discovery')
    network, construction, profile = batch['network'], batch['construction'], batch['profile']
    expected = wallet_identity(network, construction, profile, batch['account'], batch['wallet_tag'], version)
    _hex(batch['wallet_id'], 32, 'wallet_id')
    if batch['wallet_id'] != expected:
        raise ValueError('wallet identity mismatch')
    vaults = batch['vaults']
    if type(vaults) is not list or not 1 <= len(vaults) <= MAX_VAULTS:
        raise ValueError('batch requires 1..128 vaults')
    coordinates, seen_commitments, clean_vaults = set(), set(), []
    for value in vaults:
        clean, _, commitments = _vault(value, construction, profile)
        coordinate = (clean['role'], clean['index'])
        if coordinate in coordinates:
            raise ValueError('duplicate vault coordinate')
        coordinates.add(coordinate)
        if any(item in seen_commitments for item in commitments):
            raise ValueError('commitment reused across vaults')
        seen_commitments.update(commitments)
        clean_vaults.append(clean)
    result = dict(format=FORMAT, version=version, derivation_version=version,
                network=network, construction=construction, profile=profile,
                account=batch['account'], wallet_tag=batch['wallet_tag'], wallet_id=expected, vaults=clean_vaults)
    if version == 2: result['purpose'] = batch['purpose']
    return result


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _constant(value):
    raise ValueError(f'non-JSON numeric constant: {value}')


def parse_public(data):
    """Parse at most 2 MiB of UTF-8 JSON; duplicate keys always fail."""
    if type(data) not in (str, bytes) or len(data) > MAX_BYTES:
        raise ValueError('public batch must be UTF-8 text/bytes of at most 2 MiB')
    try:
        if type(data) is str:
            data = data.encode('utf-8')
        if len(data) > MAX_BYTES:
            raise ValueError('public batch exceeds 2 MiB')
        text = data.decode('utf-8')
        value = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
        return validate_public(value)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError('invalid public batch encoding or nesting') from exc


def encode_public(batch):
    """Serialize a validated public batch deterministically as UTF-8 JSON."""
    data = json.dumps(validate_public(batch), sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True, allow_nan=False).encode('utf-8')
    if len(data) > MAX_BYTES:
        raise ValueError('public batch exceeds 2 MiB')
    return data


def make_public_batch(*, network, construction, profile, account, wallet_tag, vaults, version=VERSION, purpose=None):
    """Export helper accepting public fields only, never a secret-bearing Lock."""
    value = dict(format=FORMAT, version=version, derivation_version=version,
                 network=network, construction=construction, profile=profile,
                 account=account, wallet_tag=wallet_tag,
                 wallet_id=wallet_identity(network, construction, profile, account, wallet_tag, version),
                 vaults=vaults)
    if version == 2: value['purpose'] = 'discovery' if purpose is None else purpose
    elif purpose is not None: raise ValueError('v1 has no purpose field')
    return validate_public(value)


def reconstruct_public(batch):
    """Return derived funding information, not included as trusted wire fields.

    Legacy has no address: fund its bare script and identify it by outpoint.
    """
    clean = validate_public(batch)
    result = []
    for vault in clean['vaults']:
        _, code, _ = _vault(vault, clean['construction'], clean['profile'])
        segwit = clean['construction'] == 'segwit-pins'
        result.append(dict(role=vault['role'], index=vault['index'], script=code.hex(),
                           script_pubkey=(b'\x00\x20' + hashlib.sha256(code).digest()).hex() if segwit else code.hex(),
                           address=tx.p2wsh_address(clean['network'], code) if segwit else None))
    return result
