"""PSBT wire boundary regressions. Run from the implementation-app directory."""
import json
from pathlib import Path
import unittest

from qsb2.coldcard.psbt import PSBT, Reader, compact, proprietary, proprietary_parts, MAX_BYTES
from qsb2.tx import Tx, Input


def example():
    tx = Tx()
    tx.inputs = [Input('12' * 32, 3, 0x80000000)]
    tx.outputs = [(10000, b'\x00\x14' + b'\x34' * 20)]
    return PSBT({b'\x00': tx.serialize(False), proprietary(1): b'\x00\x01'},
                [{proprietary(1): bytes(range(47))}],
                [{proprietary(1): bytes(reversed(range(47)))}])


class WireTests(unittest.TestCase):
    def test_scoped_proprietary_and_unknown_roundtrip(self):
        obj = example()
        for mapping in [obj.global_map] + obj.inputs + obj.outputs:
            mapping[proprietary(300, b'\x01', b'another-app')] = b'preserve me'
            mapping[b'\x80opaque'] = b'unknown'
        raw = obj.serialize()
        self.assertEqual(PSBT.parse(raw), obj)
        self.assertEqual(PSBT.parse(raw).serialize(), raw)
        self.assertEqual(proprietary_parts(proprietary(300)), (b'COLDCARD-PQSB', 300, b''))

    def test_duplicate_keys_every_scope(self):
        from qsb2.coldcard.psbt import MAGIC, write_map
        obj = example()
        maps = [obj.global_map] + obj.inputs + obj.outputs
        for target in range(3):
            chunks = [write_map(m) for m in maps]
            record = write_map({proprietary(1): b'evil'})[:-1]
            chunks[target] = chunks[target][:-1] + record + b'\x00'
            with self.assertRaisesRegex(ValueError, 'duplicate'):
                PSBT.parse(MAGIC + b''.join(chunks))

    def test_truncation_and_trailing_data(self):
        raw = example().serialize()
        for end in range(len(raw)):
            with self.assertRaises(ValueError):
                PSBT.parse(raw[:end])
        with self.assertRaises(ValueError):
            PSBT.parse(raw + b'\x00')
        with self.assertRaises(ValueError):
            PSBT.parse(b'x' * (MAX_BYTES + 1))

    def test_noncanonical_lengths_types_and_proprietary_subtype(self):
        for raw in (b'\xfd\x01\x00', b'\xfe\xff\x00\x00\x00', b'\xff' + b'\x01' + b'\x00' * 7):
            with self.assertRaises(ValueError):
                Reader(raw).number()
        for key in (b'\xfd\xfc\x00', b'\xfc\x01x\xfd\x01\x00', b'\xfc\x04ab'):
            obj = example()
            obj.inputs[0][key] = b''
            with self.assertRaises(ValueError):
                obj.serialize()
        for n in (0, 252, 253, 65535, 65536, 0xffffffff, 0x100000000):
            self.assertEqual(Reader(compact(n)).number(), n)

    def test_version_and_shape(self):
        for version in (b'', b'\x00', b'\x02\x00\x00\x00'):
            obj = example()
            obj.global_map[b'\xfb'] = version
            with self.assertRaises(ValueError):
                obj.serialize()
        for key in (b'\x00bad', b'\xfbbad', b'\x02'):
            obj = example()
            obj.global_map[key] = b''
            with self.assertRaises(ValueError):
                obj.serialize()
        obj = example()
        obj.outputs.append({})
        with self.assertRaises(ValueError):
            obj.serialize()

    def test_unsigned_tx_is_strict(self):
        tx = Tx()
        tx.inputs = [Input('12' * 32, 0, script_sig=b'\x51')]
        tx.outputs = [(1, b'\x51')]
        for damage in ('script', 'duplicate', 'amount', 'witness', 'noncanonical'):
            tx.inputs[0].script_sig = b'\x51' if damage == 'script' else b''
            tx.inputs = tx.inputs[:1]
            tx.inputs[0].witness = [b'x'] if damage == 'witness' else []
            tx.outputs = [(-1 if damage == 'amount' else 1, b'\x51')]
            if damage == 'duplicate':
                tx.inputs.append(tx.inputs[0])
            raw = tx.serialize()
            if damage == 'noncanonical':
                raw = raw[:4] + b'\xfd\x01\x00' + raw[5:]
            with self.assertRaises(ValueError):
                PSBT({b'\x00': raw}, [{}], [{}]).serialize()

    def test_shared_wire_fixture(self):
        path = Path(__file__).with_name('psbt-wire-v1.json')
        fixture = json.loads(path.read_text())
        obj = example()
        self.assertEqual(obj.serialize().hex(), fixture['hex'])
        self.assertEqual(PSBT.parse(bytes.fromhex(fixture['hex'])), obj)


if __name__ == '__main__':
    unittest.main()
