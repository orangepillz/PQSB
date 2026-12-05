"""PUBLIC v1 secret test vectors. All secrets here are intentionally compromised."""
import argparse
import hashlib
import hmac
import json
from pathlib import Path
import sys
import unicodedata

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parents[1]))
import derivation_oracle as derive

REFERENCE_COMMIT = '944bc932151ea61bfd4774b6855a36a2b96b62bb'
FIXTURE_UID = bytes(range(12))
FIXTURE_COUNTER = 7

MNEMONIC = 'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about'
PASSPHRASE = 'TREZOR'
KNOWN_SEED = ('c55257c360c07c72029aebc1b53c05ed0362ada38ead3e3e9efa3708e53495531'
              'f09a6987599d18264c1e1c92f2cf141630c7a3c4ab7c81b2f001698e7463b04')


def bip39_seed(phrase=MNEMONIC, passphrase=PASSPHRASE):
    # Development fixture helper only; production Q must use its active binary seed.
    return hashlib.pbkdf2_hmac('sha512', unicodedata.normalize('NFKD', phrase).encode(),
                              b'mnemonic' + unicodedata.normalize('NFKD', passphrase).encode(), 2048, 64)


def reference_lock(secret):
    from qsb2 import p2wsh_pins, legacy_four
    coord = secret['coordinates']
    if coord.construction == 'segwit-pins':
        lengths, count, pins = derive.SEGWIT[coord.profile]
        return p2wsh_pins.PinLock(secret['scalars'][0], secret['cosigner'], lengths, pins)
    lengths, selections, count, sizes = derive.LEGACY[coord.profile]
    return legacy_four.Lock(lengths, selections, secret['scalars'], secret['auxiliary'], secret['cosigner'])


def generate(version=1):
    from qsb2.tx import p2wsh_address
    seed = bip39_seed()
    if seed.hex() != KNOWN_SEED:
        raise RuntimeError('BIP39 fixture seed mismatch')
    result = {'format': 'pqsb-secret-test-vectors', 'version': version,
              'status': 'PUBLIC SECRET TEST FIXTURES; NOT A WALLET EXPORT; NEVER FUND',
              'reference_commit': REFERENCE_COMMIT, 'mnemonic': MNEMONIC, 'passphrase': PASSPHRASE,
              'binary_seed_hex': seed.hex(), 'root_hex': hmac.digest(seed, derive.ROOT_DOMAIN + version.to_bytes(2,'big'), 'sha512').hex(),
              'account_origin': {'device_uid_hex': FIXTURE_UID.hex(), 'counter': FIXTURE_COUNTER}, 'vectors': []}
    if version == 2:
        result.pop('account_origin')
        result['account_index'] = '0'
    for network in derive.NETWORKS:
        for construction, profiles in [('segwit-pins', derive.SEGWIT), ('legacy', derive.LEGACY)]:
            for profile in profiles:
                coord = derive.Coordinates(network, construction, profile, derive.account_id(FIXTURE_UID, FIXTURE_COUNTER) if version==1 else bytes(32), 'receive', 0, version)
                secret = derive.derive(seed, coord)
                lock = reference_lock(secret)  # Constructor enforces pinned scalar/setup constraints.
                item = dict(network=network, construction=construction, profile=profile, account=coord.account.hex(),
                            role=coord.role, index=coord.index, version=coord.version,
                            coordinates_hex=coord.encode().hex(), scalars=[[f'{s:064x}' for s in row] for row in secret['scalars']],
                            auxiliary=[x.hex() for x in secret['auxiliary']], cosigner=f'{secret["cosigner"]:064x}',
                            wallet_tag=derive.wallet_tag(seed, coord).hex(), public_key=lock.pub.hex(), commitments=[x.hex() for x in lock.coms], script_hex=lock.script.hex(),
                            script_sha256=hashlib.sha256(lock.script).hexdigest())
                if construction == 'segwit-pins':
                    item['address'] = p2wsh_address(network, lock.script)
                else:
                    item['scalar_commitments'] = [[x.hex() for x in row] for row in lock.scoms]
                    item['funding'] = 'bare scriptPubKey; no ordinary address; nonstandard miner submission'
                result['vectors'].append(item)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true')
    parser.add_argument('--version', type=int, choices=(1,2), default=1)
    args = parser.parse_args()
    result = generate(args.version)
    file = ROOT / ('derivation-v%d-vectors.json' % args.version)
    if args.write:
        file.write_text(json.dumps(result, indent=2) + '\n')
    elif json.loads(file.read_text()) != result:
        raise SystemExit('v1 secret test vectors mismatch')
    print('26 construction/profile/network vectors match' if not args.write else 'wrote PUBLIC TEST vectors')


if __name__ == '__main__':
    main()
