"""Bounded PSBTv0 wire codec. Public data only; this is not signing approval.

Transaction ownership, PQSB metadata, and returned signatures must additionally
be validated by the request/device layers. Unknown records survive serialization.
"""
from dataclasses import dataclass

MAX_BYTES = 512_000
MAX_RECORDS = 1024
MAX_KEY = 1024
MAX_IO = 256
PREFIX = b'COLDCARD-PQSB'
MAGIC = b'psbt\xff'


def compact(n):
    if type(n) is not int or not 0 <= n <= 0xffffffffffffffff:
        raise ValueError('invalid CompactSize integer')
    if n < 253:
        return bytes([n])
    width = 2 if n <= 65535 else 4 if n <= 0xffffffff else 8
    return bytes([{2: 253, 4: 254, 8: 255}[width]]) + n.to_bytes(width, 'little')


class Reader:
    def __init__(self, raw):
        if type(raw) is not bytes or len(raw) > MAX_BYTES:
            raise ValueError('expected bounded binary data')
        self.raw, self.at = raw, 0

    def take(self, n):
        if n < 0 or n > len(self.raw) - self.at:
            raise ValueError('truncated binary data')
        out = self.raw[self.at:self.at + n]
        self.at += n
        return out

    def number(self):
        first = self.take(1)[0]
        if first < 253:
            return first
        width = {253: 2, 254: 4, 255: 8}[first]
        value = int.from_bytes(self.take(width), 'little')
        if value < {2: 253, 4: 65536, 8: 0x100000000}[width]:
            raise ValueError('noncanonical CompactSize')
        return value

    def blob(self, maximum=MAX_BYTES):
        length = self.number()
        if length > maximum:
            raise ValueError('length exceeds limit')
        return self.take(length)

    def end(self):
        if self.at != len(self.raw):
            raise ValueError('unexpected trailing bytes')


def key_type(key):
    reader = Reader(key)
    return reader.number(), reader.raw[reader.at:]


def proprietary(subtype, data=b'', prefix=PREFIX):
    if type(prefix) is not bytes or not prefix or type(data) is not bytes:
        raise ValueError('invalid proprietary key')
    return b'\xfc' + compact(len(prefix)) + prefix + compact(subtype) + data


def proprietary_parts(key):
    kind, rest = key_type(key)
    if kind != 252:
        return None
    reader = Reader(rest)
    prefix = reader.blob(MAX_KEY)
    subtype = reader.number()
    return prefix, subtype, reader.raw[reader.at:]


def _check_key(key):
    if type(key) is not bytes or not 1 <= len(key) <= MAX_KEY:
        raise ValueError('invalid PSBT key')
    kind, _ = key_type(key)
    if kind == 252:
        proprietary_parts(key)


def read_map(reader):
    result = {}
    while True:
        key = reader.blob(MAX_KEY)
        if not key:
            return result
        _check_key(key)
        if key in result:
            raise ValueError('duplicate PSBT key')
        if len(result) >= MAX_RECORDS:
            raise ValueError('too many PSBT records')
        result[key] = reader.blob()


def write_map(mapping):
    if type(mapping) is not dict or len(mapping) > MAX_RECORDS:
        raise ValueError('invalid PSBT map')
    result = bytearray()
    for key in sorted(mapping):
        _check_key(key)
        value = mapping[key]
        if type(value) is not bytes or len(value) > MAX_BYTES:
            raise ValueError('invalid PSBT value')
        result.extend(compact(len(key)) + key + compact(len(value)) + value)
        if len(result) > MAX_BYTES:
            raise ValueError('PSBT map exceeds limit')
    return bytes(result) + b'\x00'


def unsigned_shape(raw):
    """Strict legacy-serialization unsigned TX; no witness/scriptSig, bounded IO."""
    reader = Reader(raw)
    reader.take(4)
    inputs = reader.number()
    if not 1 <= inputs <= MAX_IO:
        raise ValueError('invalid unsigned transaction input count')
    outpoints = set()
    for _ in range(inputs):
        outpoint = reader.take(36)
        if outpoint in outpoints:
            raise ValueError('duplicate transaction input')
        outpoints.add(outpoint)
        if reader.blob(10_000):
            raise ValueError('unsigned transaction has scriptSig')
        reader.take(4)
    outputs = reader.number()
    if not 1 <= outputs <= MAX_IO:
        raise ValueError('invalid unsigned transaction output count')
    total = 0
    for _ in range(outputs):
        value = int.from_bytes(reader.take(8), 'little')
        total += value
        if total > 21_000_000 * 100_000_000:
            raise ValueError('transaction amount exceeds money range')
        reader.blob(10_000)
    reader.take(4)
    reader.end()
    return inputs, outputs


@dataclass
class PSBT:
    global_map: dict
    inputs: list
    outputs: list

    def validate_shape(self):
        for key in self.global_map:
            kind, data = key_type(key)
            if kind in (0, 251) and data:
                raise ValueError('global singleton field has key data')
            if kind in (2, 3, 4, 5, 6):
                raise ValueError('PSBTv2 field in PSBTv0')
        if b'\x00' not in self.global_map:
            raise ValueError('missing unsigned transaction')
        if self.global_map.get(b'\xfb', b'\x00' * 4) != b'\x00' * 4:
            raise ValueError('only PSBTv0 is supported')
        count_in, count_out = unsigned_shape(self.global_map[b'\x00'])
        if len(self.inputs) != count_in or len(self.outputs) != count_out:
            raise ValueError('PSBT map count does not match transaction')
        return count_in, count_out

    def serialize(self):
        self.validate_shape()
        result = bytearray(MAGIC)
        for mapping in [self.global_map] + self.inputs + self.outputs:
            result.extend(write_map(mapping))
            if len(result) > MAX_BYTES:
                raise ValueError('PSBT exceeds limit')
        return bytes(result)

    @classmethod
    def parse(cls, raw):
        reader = Reader(raw)
        if reader.take(5) != MAGIC:
            raise ValueError('invalid PSBT magic')
        global_map = read_map(reader)
        if b'\x00' not in global_map:
            raise ValueError('missing unsigned transaction')
        count_in, count_out = unsigned_shape(global_map[b'\x00'])
        result = cls(global_map, [read_map(reader) for _ in range(count_in)],
                     [read_map(reader) for _ in range(count_out)])
        reader.end()
        result.validate_shape()
        return result
