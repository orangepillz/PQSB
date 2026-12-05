# Enumerable seed-only derivation, version 2

This is a new derivation version. Version 1 remains byte-for-byte unchanged and
requires its original public account metadata. Never relabel a v1 wallet as v2
or silently move funded vaults. Deterministic key recovery, public discovery and
safe signing authorization are three separate properties.

## Exact mathematics

Use the active BIP39 **binary seed**, including its passphrase, and all v1 scalar
sampling, auxiliary rejection, purpose names and construction parameters. Pure
imported XPRVs do not supply that input. No extra salt, device identity, counter,
entropy or separately backed-up coordinate is used in v2 mathematical derivation.

The coordinate remains exactly 47 bytes with the v1 offsets:

| Offset | Bytes | Meaning |
| --- | --- | --- |
| 0 | 2 | `0002` |
| 2 | 1 | network: main=0, regtest=1 |
| 3 | 1 | construction: segwit-pins=0, legacy=1 |
| 4 | 2 | profile, unsigned big endian |
| 6 | 32 | **28 zero bytes followed by U32BE(account_index)** |
| 38 | 1 | role: receive=0, change=1 |
| 39 | 8 | vault index, unsigned big endian |

Account indexes cover 0 through 2^32−1; vault indexes cover 0 through 2^64−1.
Nonzero reserved account bytes are invalid. These mathematical bounds are not
permission to allocate or an assertion that an exhaustive scan is practical.

`root = HMAC-SHA512(binary_seed, ASCII("COLDCARD-PQSB/ROOT") || 00 || 0002)`.
Use the existing `COLDCARD-PQSB/STREAM\0` and `COLDCARD-PQSB/WALLET-TAG\0`
domains with the version-2 coordinates exactly as v1 specifies. The tag uses
coordinates `[0:38]`. Both the root and context therefore separate versions.
All 13 profiles, both networks and both roles retain their original definitions.

Public JSON retains the v1 fields and adds exactly one required field,
`purpose`, whose value is `allocated` or `discovery`. Both `version` and
`derivation_version` equal integer 2. The `account` field is the canonical
64-character lowercase hexadecimal encoding above. Purpose is immutable batch workflow metadata, excluded from wallet identity,
wallet tags, coordinates and shared wallet metadata. No redundant `account_index`
field is accepted in a public batch. Wallet identity uses the original public
wallet hash expression with U16BE(2), including the seed-bound public wallet tag.
Scripts and addresses are reconstructed from public commitments, never trusted
from a host-supplied address field. Matching tags/IDs establish consistency, not
ownership, freshness or authority. The Q must verify ownership itself.

The PQSB PSBT proprietary global protocol subtype 1 is `0002`. Input and change
coordinates must have the same version. The request binding domain is
`COLDCARD-PQSB/REQUEST\0 || 0002`; all other binding inputs remain unchanged.
The PSBT container is still BIP174 version 0 and the Bitcoin transaction version
is still 2. The locktime-first nonce policy, exact one-input shape and size limits
are unchanged. Version-1 PSBTs retain their exact domain and byte encoding.

## Recovery and authority

A replacement Q can reproduce v2 keys/public material from the mnemonic and
passphrase alone. It does not need the original UID, epoch, account export or
backup. A wrong passphrase produces a different valid namespace; an empty scan
is not proof of a wrong passphrase or absence of funds outside coverage.

Discovery must be callable without authority enrollment and must not advance
allocation floors or create spend permission. UID and authenticated epochs may
protect a device journal but cannot affect v2 keys, scripts, addresses or IDs.
An unspent output cannot exclude an already signed but unbroadcast transaction.
A fresh journal/UID/epoch must not authorize an old coordinate again.

Two devices with the same seed/passphrase have the same namespace. Independent
journals cannot coordinate one-time use. Pure derivation and discovery exports always default to `purpose: "discovery"`.
Q normal exports may use `allocated` only after checking trusted fresh-seed
provenance and an unused allocated journal record, and showing wallet ID, role and
index on the device. That firmware authority gate is a separate implementation.
A purpose string is not authenticated proof and NEVER confers signing authority.

An ordinary import of `allocated` material can populate a finite receiving/change
pool if that wallet has never been quarantined. Any `discovery` import, including
ordinary/QR import, permanently quarantines its wallet. Explicit recovery and bulk
imports quarantine even `allocated` batches. Later allocated batches cannot clear
quarantine. V2 quarantine is scoped to wallet ID: unrelated seeds/passphrases with
account index zero do not disable each other. V1 account quarantine is unchanged.
Backup restoration quarantines every restored wallet.

A quarantined funded vault may be used to prepare a no-change sweep PSBT; this is
an unsigned proposal, and Q must refuse it without trusted one-time authority.
An unquarantined allocated pool can prepare normal change from its finite unused
records. Host modification of `purpose` cannot create Q authority; users must
verify receiving information and allocation status on Q. Device discovery on an
original authority must freeze future allocations before exposing unallocated
ranges. No safe replacement-device spend recovery or fresh-seed provisioning
mechanism is established by this companion PR.

## Vectors and compatibility

`tests/coldcard/derivation-v2-vectors.json` has 26 intentionally compromised
secret test cases (two networks × 13 profiles), using the same known BIP39
mnemonic/passphrase as v1 and account index zero. It is not a wallet export.
`public-v2-vectors.json` contains only their exact public batches. Production
watch modules never import the test oracle. Device cross-implementation tests
must match the coordinate/root/tag/scalar/auxiliary/public/script vectors.
The complete v1 vectors still regenerate identically.
