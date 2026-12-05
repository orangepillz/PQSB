"""Public-import tests; all derivation here uses intentionally compromised fixtures."""
import copy
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from qsb2 import ecc, legacy_four, p2wsh_pins
from qsb2.coldcard import public
from qsb2.coldcard.parameters import SEGWIT, LEGACY
from derivation_oracle import Coordinates, derive, account_id, wallet_tag
from vectors import bip39_seed, reference_lock


class PublicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.samples = []
        seed = bip39_seed()
        account = account_id(bytes(range(12)), 7)
        for network in ('main', 'regtest'):
            for construction, profiles in (('segwit-pins', SEGWIT), ('legacy', LEGACY)):
                for profile in profiles:
                    coord = Coordinates(network, construction, profile, account, 'receive', 0)
                    lock = reference_lock(derive(seed, coord))
                    vectors = [lock.coms] if construction == 'segwit-pins' else lock.scoms
                    auxiliary = [] if construction == 'segwit-pins' else lock.coms
                    vault = dict(role='receive', index='0', cosigner=lock.pub.hex(),
                                 scalar_commitments=[[x.hex() for x in row] for row in vectors],
                                 auxiliary_commitments=[x.hex() for x in auxiliary])
                    batch = public.make_public_batch(network=network, construction=construction,
                                                     profile=profile, account=account.hex(),
                                                     wallet_tag=wallet_tag(seed, coord).hex(), vaults=[vault])
                    cls.samples.append((batch, lock.script))

    def sample(self, legacy=False):
        return copy.deepcopy(next(b for b, _ in self.samples if (b['construction'] == 'legacy') == legacy))

    def rejects(self, batch):
        with self.assertRaises(ValueError):
            public.parse_public(json.dumps(batch))

    def test_all_profiles_match_reference_without_secret_constructors(self):
        with ExitStack() as stack:
            for target in ('qsb2.legacy_four.Lock.__init__', 'qsb2.legacy_four.Lock.generate',
                           'qsb2.p2wsh_pins.PinLock.__init__', 'qsb2.p2wsh_pins.PinLock.generate',
                           'qsb2.p2wsh.Lock.__init__', 'qsb2.p2wsh.Lock.generate',
                           'os.urandom', 'secrets.randbelow', 'secrets.SystemRandom', 'random.Random'):
                stack.enter_context(patch(target, side_effect=AssertionError('secret operation')))
            for batch, expected in self.samples:
                with self.subTest(network=batch['network'], construction=batch['construction'], profile=batch['profile']):
                    parsed = public.parse_public(public.encode_public(batch))
                    self.assertEqual(parsed, batch)
                    result = public.reconstruct_public(parsed)[0]
                    self.assertEqual(result['script'], expected.hex())
                    if batch['construction'] == 'legacy':
                        self.assertEqual(result['script_pubkey'], expected.hex())
                        self.assertIsNone(result['address'])
                    else:
                        self.assertEqual(result['script_pubkey'], '0020' + hashlib.sha256(expected).hexdigest())
                        self.assertTrue(result['address'].startswith('bc1' if batch['network'] == 'main' else 'bcrt1'))

    def test_public_fixture_matches_all_reference_exports(self):
        path = Path(__file__).with_name('public-v1-vectors.json')
        fixture = json.loads(path.read_text())
        self.assertEqual(fixture, [batch for batch, _ in self.samples])
        self.assertEqual(len(fixture), 26)
        for batch in fixture:
            self.assertEqual(public.parse_public(public.encode_public(batch)), batch)

    def test_identity_and_independent_copy(self):
        batch = self.sample()
        expected = hashlib.sha256(b'COLDCARD-PQSB/WALLET\0\x00\x01\x00\x00\x00\x40' + bytes.fromhex(batch['account']) + bytes.fromhex(batch['wallet_tag'])).hexdigest()
        self.assertEqual(batch['wallet_id'], expected)
        clean = public.validate_public(batch)
        batch['vaults'][0]['scalar_commitments'][0][0] = '00' * 20
        self.assertNotEqual(clean, batch)
        self.assertEqual(public.encode_public(clean), public.encode_public(public.parse_public(public.encode_public(clean))))

    def test_seed_tag_separates_passphrases_and_is_not_authentication(self):
        batch = self.sample()
        coord = Coordinates(batch['network'], batch['construction'], batch['profile'],
                            bytes.fromhex(batch['account']), 'receive', 0)
        tag = wallet_tag(bip39_seed(), coord)
        other = wallet_tag(bip39_seed(passphrase='different passphrase'), coord)
        self.assertNotEqual(tag, other)
        identity_args = (coord.network, coord.construction, coord.profile, coord.account.hex())
        self.assertNotEqual(public.wallet_identity(*identity_args, tag.hex()),
                            public.wallet_identity(*identity_args, other.hex()))
        changed_role_index = Coordinates(coord.network, coord.construction, coord.profile,
                                         coord.account, 'change', 18446744073709551615)
        self.assertEqual(tag, wallet_tag(bip39_seed(), changed_role_index))
        # A copied or invented tag remains structurally valid: no ownership proof.
        batch['wallet_tag'] = '00' * 32
        self.rejects(batch)  # Old identity no longer matches the new tag.
        batch['wallet_id'] = public.wallet_identity(*identity_args, batch['wallet_tag'])
        self.assertEqual(public.validate_public(batch), batch)
        for malformed in ('aa' * 31, 'aa' * 33, 'AA' * 32, 0, None):
            batch['wallet_tag'] = malformed
            self.rejects(batch)

    def test_strict_metadata(self):
        mutations = {'format': 'pqsb-secret-test-vectors', 'version': True,
                     'derivation_version': 2, 'network': 'test', 'construction': 'p2sh',
                     'profile': True, 'account': 'AA' * 32, 'wallet_tag': 'AA' * 32, 'wallet_id': '00' * 32,
                     'seed': 'never accepted', 'vaults': []}
        for key, value in mutations.items():
            with self.subTest(key=key):
                batch = self.sample(); batch[key] = value; self.rejects(batch)
        for key in self.sample():
            batch = self.sample(); del batch[key]; self.rejects(batch)
        self.rejects({'format': 'pqsb-secret-test-vectors', 'version': 1})

    def test_uint64_string_coordinates(self):
        for value in ('0', '9007199254740993', '18446744073709551615'):
            batch = self.sample(); batch['vaults'][0]['index'] = value
            self.assertEqual(public.validate_public(batch)['vaults'][0]['index'], value)
        for value in (0, True, -1, '', '01', '-1', '+1', ' 1', '1.0', '18446744073709551616'):
            batch = self.sample(); batch['vaults'][0]['index'] = value; self.rejects(batch)

    def test_vault_fields_points_lengths_and_commitments(self):
        for key, value in [('role', 'other'), ('secret', '00'), ('cosigner', '04' + '00' * 32),
                           ('cosigner', '02' + ecc.P.to_bytes(32, 'big').hex()),
                           ('scalar_commitments', []), ('auxiliary_commitments', ['00' * 20])]:
            batch = self.sample(); batch['vaults'][0][key] = value; self.rejects(batch)
        for key in self.sample()['vaults'][0]:
            batch = self.sample(); del batch['vaults'][0][key]; self.rejects(batch)
        batch = self.sample(); batch['vaults'][0]['cosigner'] = '02' + '00' * 32; self.rejects(batch)
        for value in ('AA' * 20, '00' * 19, 'gg' * 20, 42):
            batch = self.sample(); batch['vaults'][0]['scalar_commitments'][0][0] = value; self.rejects(batch)
        batch = self.sample(); row = batch['vaults'][0]['scalar_commitments'][0]; row[1] = row[0]; self.rejects(batch)
        batch = self.sample(True)
        batch['vaults'][0]['scalar_commitments'][0][0] = bytes([0x30, 17, 2, 12] + [1] * 12 + [2, 1, 1, 1]).hex()
        self.rejects(batch)

    def test_duplicates_and_batch_bounds(self):
        batch = self.sample(); batch['vaults'] *= 2; self.rejects(batch)
        batch = self.sample(); second = copy.deepcopy(batch['vaults'][0]); second['index'] = '1'
        batch['vaults'].append(second); self.rejects(batch)
        batch = self.sample(); template = batch['vaults'][0]; batch['vaults'] = []
        for index in range(128):
            vault = copy.deepcopy(template); vault['index'] = str(index)
            vault['scalar_commitments'] = [[hashlib.sha256(f'{index}/{j}'.encode()).digest()[:20].hex() for j in range(79)]]
            batch['vaults'].append(vault)
        self.assertEqual(len(public.parse_public(public.encode_public(batch))['vaults']), 128)
        batch['vaults'].append(copy.deepcopy(template)); self.rejects(batch)

    def test_json_limits_duplicates_encoding(self):
        encoded = public.encode_public(self.sample()).decode()
        for bad in ('{"version":1,' + encoded[1:], encoded.replace('"index":"0"', '"index":"0","index":"0"'),
                    encoded.replace('"version":1', '"version":NaN'), b'\xff', b' ' * (public.MAX_BYTES + 1),
                    '\ud800', '[' * 2000 + ']' * 2000):
            with self.assertRaises(ValueError):
                public.parse_public(bad)


if __name__ == '__main__':
    unittest.main()
