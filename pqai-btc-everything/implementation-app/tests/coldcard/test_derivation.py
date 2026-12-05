import argparse
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import random
import sys
import unittest
from unittest.mock import patch

import vectors
import derivation_oracle as derive


class DerivationTest(unittest.TestCase):
    def setUp(self):
        self.seed = vectors.bip39_seed()
        self.coord = derive.Coordinates('regtest', 'segwit-pins', 80, bytes(32), 'receive', 0)

    def test_public_bip39_vector_and_unicode_normalization(self):
        self.assertEqual(self.seed.hex(), vectors.KNOWN_SEED)
        self.assertEqual(vectors.bip39_seed(passphrase='é'), vectors.bip39_seed(passphrase='e\u0301'))
        self.assertNotEqual(self.seed, vectors.bip39_seed(passphrase=''))

    def test_account_namespace_and_recovery_metadata(self):
        account = derive.account_id(bytes(range(12)), 7)
        self.assertEqual(account.hex(), 'cec0c23e753d1c6fee7677bbb0b9c7cfca553af3fcfbe9c8050f010b72732eda')
        self.assertNotEqual(account, derive.account_id(bytes(range(12)), 8))
        self.assertNotEqual(account, derive.account_id(bytes(12), 7))
        for uid, counter in ((bytes(11), 7), (bytes(13), 7), (bytes(12), -1),
                             (bytes(12), 1 << 32), (bytes(12), True)):
            with self.assertRaises(ValueError):
                derive.account_id(uid, counter)
        # Math permits an opaque recovery account without reading live hardware.
        recovered = derive.derive(self.seed, replace(self.coord, account=account))
        self.assertEqual(recovered, derive.derive(self.seed, replace(self.coord, account=account)))

    def test_all_reference_constructions_and_golden_vectors(self):
        from qsb2 import p2wsh_pins, legacy_four
        self.assertEqual(derive.SEGWIT, p2wsh_pins.LEVELS)
        self.assertEqual(derive.LEGACY, legacy_four.LEVELS)
        expected = json.loads((vectors.ROOT / 'derivation-v1-vectors.json').read_text())
        self.assertEqual(vectors.generate(), expected)
        self.assertEqual(len(expected['vectors']), 26)
        self.assertEqual(len({v['script_sha256'] for v in expected['vectors']}), 26)

    def test_recovery_and_coordinate_separation(self):
        original = derive.derive(self.seed, self.coord)
        self.assertEqual(original, derive.derive(self.seed, self.coord))
        alternatives = [replace(self.coord, network='main'), replace(self.coord, profile=88),
                        replace(self.coord, account=b'\x01' + bytes(31)), replace(self.coord, role='change'),
                        replace(self.coord, index=1), replace(self.coord, construction='legacy', profile=124)]
        keys = {original['cosigner']}
        scripts = {vectors.reference_lock(original).script}
        for coord in alternatives:
            material = derive.derive(self.seed, coord)
            self.assertNotIn(material['cosigner'], keys)
            keys.add(material['cosigner'])
            script = vectors.reference_lock(material).script
            self.assertNotIn(script, scripts)
            scripts.add(script)
        different_passphrase = derive.derive(vectors.bip39_seed(passphrase=''), self.coord)
        self.assertNotEqual(original['scalars'], different_passphrase['scalars'])

    def test_public_wallet_tag_separates_seed_and_passphrase(self):
        tag = derive.wallet_tag(self.seed, self.coord)
        self.assertEqual(len(tag), 32)
        self.assertEqual(tag, derive.wallet_tag(self.seed, replace(self.coord, role='change', index=123)))
        for seed in (vectors.bip39_seed(passphrase=''), bytes(range(64))):
            self.assertNotEqual(tag, derive.wallet_tag(seed, self.coord))
        for coord in (replace(self.coord, network='main'), replace(self.coord, profile=88),
                      replace(self.coord, account=b'\x01' * 32)):
            self.assertNotEqual(tag, derive.wallet_tag(self.seed, coord))
        for bad in (b'', bytearray(64)):
            with self.assertRaises(ValueError):
                derive.wallet_tag(bad, self.coord)

    def test_coordinate_encoding_and_validation(self):
        self.assertEqual(len(self.coord.encode()), 47)
        self.assertEqual(self.coord.encode().hex(), '000101000050' + '00' * 32 + '00' + '00' * 8)
        for changes in ({'version': 3}, {'version': True}, {'index': -1}, {'index': 1 << 64}, {'index': True},
                        {'profile': 81}, {'account': b''}, {'account': '00' * 32}, {'role': 'other'}, {'network': 'test'}):
            with self.assertRaises(ValueError):
                derive.derive(self.seed, replace(self.coord, **changes))
        for seed in (b'', b'\0' * 63, b'\0' * 65, 'xpub', bytearray(64)):
            with self.assertRaises(ValueError):
                derive.derive(seed, self.coord)

    def test_stream_boundaries_and_purpose_separation(self):
        seed, context = b'\0' * 64, self.coord.encode()
        def stream(purpose='cosigner', vector=0, item=0):
            return derive.Stream(seed, context, purpose, vector, item)
        whole, parts = stream(), stream()
        self.assertEqual(whole.read(64) + whole.read(1), parts.read(13) + parts.read(51) + parts.read(1))
        outputs = {stream().read(64), stream('scalar-offset').read(64), stream(vector=1).read(64), stream(item=1).read(64)}
        self.assertEqual(len(outputs), 4)
        no_draw = stream()
        self.assertEqual(no_draw.uniform(1), 0)
        self.assertEqual(no_draw.counter, 0)
        with patch.object(no_draw, 'read', side_effect=[b'\xff', b'\x02']):
            self.assertEqual(no_draw.uniform(3), 2)
        with patch.object(no_draw, 'read', return_value=b'\xff'), patch.object(derive, 'MAX_ATTEMPTS', 2):
            with self.assertRaises(RuntimeError):
                no_draw.uniform(3)

    def test_independent_der_encoding_and_rejection(self):
        from qsb2 import script, ecc
        rng = random.Random(105)
        for _ in range(1000):
            scalar = rng.randrange(1, derive.ORDER)
            opening = derive.signature_opening(scalar)
            self.assertEqual(opening, ecc.der(derive.SHORT_R, scalar))
            self.assertTrue(derive.strict_der_signature(opening))
            self.assertEqual(derive.strict_der_signature(opening), script.is_strict_der(opening))
            for _ in range(3):
                damaged = bytearray(opening)
                damaged[rng.randrange(len(damaged))] ^= rng.randrange(1, 256)
                self.assertEqual(derive.strict_der_signature(damaged), script.is_strict_der(damaged))
        for length in range(80):
            raw = bytes(rng.randrange(256) for _ in range(length))
            self.assertEqual(derive.strict_der_signature(raw), script.is_strict_der(raw))
        with patch.object(derive, 'hash160', return_value=b'\x11' * 20), \
             patch.object(derive.Stream, 'uniform', return_value=0), patch.object(derive, 'MAX_ATTEMPTS', 2):
            with self.assertRaisesRegex(RuntimeError, 'commitment rejection'):
                derive.derive(self.seed, self.coord)
        legacy = replace(self.coord, construction='legacy', profile=124)
        with patch.object(derive, 'strict_der_signature', return_value=True), \
             patch.object(derive.Stream, 'uniform', return_value=0), patch.object(derive, 'MAX_ATTEMPTS', 2):
            with self.assertRaisesRegex(RuntimeError, 'commitment rejection'):
                derive.derive(self.seed, legacy)

    def test_legacy_auxiliary_duplicate_rejection_is_bounded(self):
        legacy = replace(self.coord, construction='legacy', profile=124)
        # Legacy scalar commitments use SHA1, so this forces auxiliary collisions only.
        with patch.object(derive, 'hash160', return_value=b'\x11' * 20), \
             patch.object(derive, 'MAX_ATTEMPTS', 64):
            with self.assertRaisesRegex(RuntimeError, 'auxiliary commitment rejection'):
                derive.derive(self.seed, legacy)

    def test_legacy_rejected_candidate_uses_next_stream_bytes(self):
        legacy = replace(self.coord, construction='legacy', profile=124)
        baseline = derive.derive(self.seed, legacy)
        original = derive.strict_der_signature
        calls = 0
        def reject_once(raw):
            nonlocal calls
            calls += 1
            return True if calls == 1 else original(raw)
        with patch.object(derive, 'strict_der_signature', side_effect=reject_once):
            retried = derive.derive(self.seed, legacy)
        self.assertNotEqual(baseline['scalars'][0][0], retried['scalars'][0][0])
        self.assertEqual(baseline['scalars'][0][1:], retried['scalars'][0][1:])
        self.assertEqual(baseline['auxiliary'], retried['auxiliary'])
        vectors.reference_lock(retried)

    def test_legacy_auxiliary_der_rejection_uses_next_candidate(self):
        legacy = replace(self.coord, construction='legacy', profile=124)
        baseline = derive.derive(self.seed, legacy)
        original = derive.strict_der_signature
        calls = 0
        first_auxiliary = sum(derive.LEGACY[124][3]) + 1
        def reject_first_auxiliary(raw):
            nonlocal calls
            calls += 1
            return True if calls == first_auxiliary else original(raw)
        with patch.object(derive, 'strict_der_signature', side_effect=reject_first_auxiliary):
            retried = derive.derive(self.seed, legacy)
        self.assertEqual(baseline['scalars'], retried['scalars'])
        self.assertNotEqual(baseline['auxiliary'][0], retried['auxiliary'][0])
        self.assertEqual(baseline['auxiliary'][1:], retried['auxiliary'][1:])
        vectors.reference_lock(retried)


def main():
    parser = argparse.ArgumentParser()
    args = parser.parse_args()
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(DerivationTest))
    raise SystemExit(0 if result.wasSuccessful() else 1)


if __name__ == '__main__':
    main()
