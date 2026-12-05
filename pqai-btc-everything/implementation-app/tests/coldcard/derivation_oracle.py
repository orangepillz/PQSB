"""Deterministic PQSB v1 secret derivation TEST ORACLE, NEVER WATCH-ONLY.

This module lives exclusively under tests. It has no production callers and
provides no authority to sign or disclose secrets. Known public fixtures only.
"""
from dataclasses import dataclass
import hashlib
import hmac
from qsb2.coldcard.parameters import VERSION, NETWORKS, CONSTRUCTIONS, ROLES, SEGWIT, LEGACY

ORDER = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
SHORT_R = 0x3B78CE563F89A0ED9414F5AA28AD0D96D6795F9C63

MAX_ATTEMPTS = 65536
ROOT_DOMAIN = b'COLDCARD-PQSB/ROOT\x00'
STREAM_DOMAIN = b'COLDCARD-PQSB/STREAM\x00'
ACCOUNT_DOMAIN = b'COLDCARD-PQSB/ACCOUNT\x00'


def uint(value, width):
    if type(value) is not int or not 0 <= value < 1 << (8 * width):
        raise ValueError('coordinate integer outside bounds')
    return value.to_bytes(width, 'big')


def account_id(device_uid, counter):
    """Recoverable public namespace; authorization must verify origin separately."""
    if type(device_uid) is not bytes or len(device_uid) != 12:
        raise ValueError('device UID must be exactly 12 public bytes')
    return hashlib.sha256(ACCOUNT_DOMAIN + uint(VERSION, 2) + device_uid + uint(counter, 4)).digest()


@dataclass(frozen=True)
class Coordinates:
    network: str
    construction: str
    profile: int
    account: bytes
    role: str
    index: int
    version: int = VERSION

    def encode(self):
        if type(self.version) is not int or self.version not in (1, 2):
            raise ValueError('unsupported derivation version')
        if self.network not in NETWORKS or self.construction not in CONSTRUCTIONS or self.role not in ROLES:
            raise ValueError('unsupported coordinate enum')
        profiles = SEGWIT if self.construction == 'segwit-pins' else LEGACY
        if type(self.profile) is not int or self.profile not in profiles:
            raise ValueError('unsupported profile')
        if type(self.account) is not bytes or len(self.account) != 32:
            raise ValueError('account must be opaque public 32 bytes')
        if self.version == 2 and self.account[:28] != bytes(28):
            raise ValueError('noncanonical v2 account index')
        return (uint(self.version, 2) + uint(NETWORKS[self.network], 1)
                + uint(CONSTRUCTIONS[self.construction], 1) + uint(self.profile, 2)
                + self.account + uint(ROLES[self.role], 1) + uint(self.index, 8))


class Stream:
    """Purpose-specific HMAC byte stream. No salt, hidden entropy, or BIP32 input."""
    def __init__(self, root, encoded_coordinates, purpose, vector=0, item=0):
        purpose_bytes = purpose.encode('ascii')
        if not purpose_bytes or len(purpose_bytes) > 255:
            raise ValueError('purpose must be 1..255 ASCII bytes')
        self.key = root
        self.prefix = (STREAM_DOMAIN + encoded_coordinates + uint(len(purpose_bytes), 1)
                       + purpose_bytes + uint(vector, 4) + uint(item, 4))
        self.counter = 0
        self.pending = b''

    def read(self, length):
        if type(length) is not int or not 0 <= length <= 64:
            raise ValueError('bounded stream read required')
        while len(self.pending) < length:
            block = hmac.digest(self.key, self.prefix + uint(self.counter, 8), 'sha512')
            self.counter += 1
            self.pending += block
        result, self.pending = self.pending[:length], self.pending[length:]
        return result

    def uniform(self, upper):
        """Unbiased integer in [0, upper), with a bounded failure policy."""
        if type(upper) is not int or not 1 <= upper <= 1 << 256:
            raise ValueError('uniform bound outside 1..2^256')
        bits = (upper - 1).bit_length()
        if not bits:
            return 0
        for _ in range(MAX_ATTEMPTS):
            value = int.from_bytes(self.read((bits + 7) // 8), 'big') & ((1 << bits) - 1)
            if value < upper:
                return value
        raise RuntimeError('uniform rejection limit reached')


def signature_opening(scalar):
    """DER encoding of fixed r and positive s, followed by SIGHASH_ALL."""
    def integer(value):
        encoded = value.to_bytes((value.bit_length() + 7) // 8 or 1, 'big')
        if encoded[0] & 128:
            encoded = b'\x00' + encoded
        return b'\x02' + bytes([len(encoded)]) + encoded
    body = integer(SHORT_R) + integer(scalar)
    return b'\x30' + bytes([len(body)]) + body + b'\x01'


def strict_der_signature(raw):
    """BIP66 structural predicate, including the trailing sighash byte."""
    if not 9 <= len(raw) <= 73 or raw[0] != 0x30 or raw[1] != len(raw) - 3:
        return False
    if raw[2] != 2 or raw[3] == 0:
        return False
    r_start, r_end = 4, 4 + raw[3]
    if r_end + 2 >= len(raw) or raw[r_end] != 2:
        return False
    s_start, s_end = r_end + 2, r_end + 2 + raw[r_end + 1]
    if s_start == s_end or s_end != len(raw) - 1:
        return False
    for start, end in ((r_start, r_end), (s_start, s_end)):
        if raw[start] & 128:
            return False
        if end - start > 1 and raw[start] == 0 and not raw[start + 1] & 128:
            return False
    return True


def hash160(data):
    return hashlib.new('ripemd160', hashlib.sha256(data).digest()).digest()


def wallet_tag(binary_seed, coordinates):
    """Public seed-bound wallet identity tag, independent of role and vault index."""
    if type(binary_seed) is not bytes or len(binary_seed) != 64:
        raise ValueError('requires the 64-byte BIP39 binary seed')
    context = coordinates.encode()[:38]
    root = hmac.digest(binary_seed, ROOT_DOMAIN + uint(coordinates.version, 2), 'sha512')
    return hmac.digest(root, b'COLDCARD-PQSB/WALLET-TAG\x00' + context, 'sha512')[:32]


def derive(binary_seed, coordinates):
    """Return dev-only secret values; must never be imported by watch-only code."""
    if type(binary_seed) is not bytes or len(binary_seed) != 64:
        raise ValueError('requires the 64-byte BIP39 binary seed, not an xpub/xprv')
    context = coordinates.encode()
    root = hmac.digest(binary_seed, ROOT_DOMAIN + uint(coordinates.version, 2), 'sha512')
    def stream(purpose, vector=0, item=0):
        return Stream(root, context, purpose, vector, item)
    legacy = coordinates.construction == 'legacy'
    if legacy:
        lengths, selections, auxiliary_count, sizes = LEGACY[coordinates.profile]
    else:
        lengths, size, pins = SEGWIT[coordinates.profile]
        sizes, auxiliary_count = (size,), 0
    limit = (1 << (8 * (max(lengths) - 28) - 1)) - 1
    lower, upper = limit + 1, (ORDER - 1) // 2 - limit
    seen, vectors = set(), []
    for vector_index, size in enumerate(sizes):
        width = (upper - lower + 1) // size
        spread = width - 2 * limit - 1
        if spread < 1 << 200:
            raise ValueError('profile has inadequate scalar-cell entropy')
        cells = list(range(size))
        shuffle = stream('scalar-cell-shuffle', vector_index)
        for position in range(size - 1, 0, -1):
            other = shuffle.uniform(position + 1)
            cells[position], cells[other] = cells[other], cells[position]
        values = []
        for position, cell in enumerate(cells):
            sampler = stream('scalar-offset', vector_index, position)
            for _ in range(MAX_ATTEMPTS):
                value = lower + cell * width + sampler.uniform(spread)
                opening = signature_opening(value)
                commitment = hashlib.sha1(opening).digest() if legacy else hash160(opening)
                if commitment not in seen and (not legacy or not strict_der_signature(commitment)):
                    seen.add(commitment)
                    values.append(value)
                    break
            else:
                raise RuntimeError('scalar commitment rejection limit reached')
        vectors.append(values)
    auxiliary = []
    for position in range(auxiliary_count):
        sampler = stream('legacy-auxiliary', item=position)
        for _ in range(MAX_ATTEMPTS):
            value = sampler.read(32)
            commitment = hash160(hashlib.sha256(value).digest())
            if commitment not in seen and not strict_der_signature(commitment):
                seen.add(commitment)
                auxiliary.append(value)
                break
        else:
            raise RuntimeError('auxiliary commitment rejection limit reached')
    cosigner = 1 + stream('cosigner').uniform(ORDER - 1)
    return {'coordinates': coordinates, 'scalars': vectors, 'auxiliary': auxiliary, 'cosigner': cosigner}
