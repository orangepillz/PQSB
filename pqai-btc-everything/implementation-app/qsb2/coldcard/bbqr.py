"""Bounded public-only BBQr transport; parsing grants no wallet/signing authority.

Compatible with Coinkite BBQr H/2/Z framing. No image or camera dependencies.
"""
import base64
import re
import zlib

MAX_PARTS = 1295
MAX_FRAME = 4296
LIMITS = {'P': (1_024_000, 512_000), 'T': (1_024_000, 512_000),
          'J': (4_194_304, 2_097_152)}
# QR alphanumeric capacity, level L; Coinkite official BBQr capacity table.
CAPACITY = (0,25,47,77,114,154,195,224,279,335,395,468,535,619,667,758,
            854,938,1046,1153,1249,1352,1460,1588,1704,1853,1990,2132,
            2223,2369,2520,2677,2840,3009,3183,3351,3537,3729,3927,4087,4296)


def _base36(n):
    alphabet = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ'
    return alphabet[n // 36] + alphabet[n % 36]


def encode(raw, file_type, *, encoding='Z', version=15):
    if type(raw) is not bytes or not raw or file_type not in LIMITS:
        raise ValueError('expected nonempty public bytes and P/T/J type')
    if len(raw) > LIMITS[file_type][1] or encoding not in ('H', '2', 'Z'):
        raise ValueError('BBQr data or encoding outside limits')
    if type(version) is not int or not 1 <= version <= 40:
        raise ValueError('invalid QR version')
    if encoding == 'Z':
        compressor = zlib.compressobj(wbits=-10)
        compressed = compressor.compress(raw) + compressor.flush()
        if len(compressed) < len(raw):
            raw = compressed
        else:
            encoding = '2'
    text = raw.hex().upper() if encoding == 'H' else base64.b32encode(raw).decode().rstrip('=')
    modulus = 2 if encoding == 'H' else 8
    chunk = (CAPACITY[version] - 8) // modulus * modulus
    count = (len(text) + chunk - 1) // chunk
    if count > MAX_PARTS or len(text) + count * 8 > LIMITS[file_type][0]:
        raise ValueError('BBQr exceeds session limits; use a denser QR or file transfer')
    prefix = 'B$' + encoding + file_type + _base36(count)
    return [prefix + _base36(i) + text[i*chunk:(i+1)*chunk] for i in range(count)]


def _decode_part(text, encoding):
    if encoding == 'H':
        if len(text) % 2 or not re.fullmatch('[0-9A-F]+', text):
            raise ValueError('invalid uppercase hex chunk')
        return bytes.fromhex(text)
    if len(text) % 8 not in (0, 2, 4, 5, 7) or not re.fullmatch('[A-Z2-7]+', text):
        raise ValueError('invalid unpadded base32 chunk')
    raw = base64.b32decode(text + '=' * ((-len(text)) % 8))
    if base64.b32encode(raw).decode().rstrip('=') != text:
        raise ValueError('noncanonical base32 bits')
    return raw


class Collector:
    def __init__(self, types=('P', 'T', 'J')):
        self.types = frozenset(types)
        if not self.types or not self.types <= LIMITS.keys():
            raise ValueError('unsupported expected BBQr types')
        self.reset()

    def reset(self):
        self.header = None
        self.parts = {}
        self.encoded = 0
        self.chunk_size = None
        self.result = None
        self.failed = False

    def add(self, frame):
        if self.failed:
            raise ValueError('BBQr session failed; reset required')
        try:
            return self._add(frame)
        except Exception:
            self.reset()
            self.failed = True
            raise

    def _add(self, frame):
        if (type(frame) is not str or not 9 <= len(frame) <= MAX_FRAME
                or not re.fullmatch(r'B\$[H2Z][PTJ][0-9A-Z]{4}[0-9A-Z]+', frame)):
            raise ValueError('invalid BBQr frame')
        encoding, file_type = frame[2:4]
        total, index = int(frame[4:6], 36), int(frame[6:8], 36)
        if file_type not in self.types or not 1 <= total <= MAX_PARTS or index >= total:
            raise ValueError('unexpected type or invalid frame index/count')
        if self.header is not None and frame[:6] != self.header:
            raise ValueError('mixed BBQr session')
        self.header = frame[:6]
        data = frame[8:]
        # Decode each bounded frame before retention to reject invalid padding bits.
        _decode_part(data, encoding)
        if index < total - 1:
            if len(data) % (2 if encoding == 'H' else 8):
                raise ValueError('nonfinal chunk alignment')
            if self.chunk_size is not None and len(data) != self.chunk_size:
                raise ValueError('nonuniform nonfinal chunks')
            self.chunk_size = len(data)
        final = data if index == total - 1 else self.parts.get(total - 1)
        if final is not None and self.chunk_size is not None and len(final) > self.chunk_size:
            raise ValueError('final chunk exceeds ordinary chunk')
        if index in self.parts:
            if self.parts[index] != data:
                raise ValueError('conflicting duplicate BBQr frame')
        else:
            if self.encoded + len(frame) > LIMITS[file_type][0]:
                raise ValueError('encoded BBQr session exceeds limit')
            self.parts[index] = data
            self.encoded += len(frame)
        complete = len(self.parts) == total
        if complete and self.result is None:
            maximum = LIMITS[file_type][1]
            chunks, size = [], 0
            decoder = zlib.decompressobj(wbits=-10) if encoding == 'Z' else None
            for i in range(total):
                chunk = _decode_part(self.parts[i], encoding)
                if decoder:
                    chunk = decoder.decompress(chunk, maximum - size + 1)
                    if decoder.unconsumed_tail or decoder.unused_data:
                        raise ValueError('oversized or trailing compressed data')
                size += len(chunk)
                if size > maximum:
                    raise ValueError('decoded BBQr session exceeds limit')
                chunks.append(chunk)
            if decoder and not decoder.eof:
                raise ValueError('truncated raw-deflate stream')
            self.result = b''.join(chunks)
            if not self.result:
                raise ValueError('empty BBQr payload')
        result = dict(received=len(self.parts), total=total, complete=complete, type=file_type)
        if complete:
            result['bytes'] = self.result
        return result
