# PQSB deterministic derivation, version 1

This specification defines the sole supported enumerable PQSB version 1.
The test-only secret oracle is separate from production watch-only code.


The test-only oracle MUST NOT be imported by production watch-only code.

## Secret input

The secret input is exactly the active wallet's 64-byte BIP39 binary seed,
including the active BIP39 passphrase. It is not mnemonic entropy bytes, a
BIP32 master/child private scalar, xprv, or xpub. Firmware must obtain this value
from its protected active-wallet context, including temporary and passphrase
wallet selection. The mathematical byte-length check cannot establish seed
provenance; the caller must do so.

No additional entropy, random salt, or separately backed-up secret pool is
required. The only other inputs are the documented public coordinates below.
Ordinary authentication/session tokens are outside this wallet derivation.

## Enumerable public account namespace

`account32 = 28 zero bytes || U32BE(account_index)`. Reject nonzero reserved
bytes. The mathematical account range is 0..2^32-1 and index range 0..2^64-1;
normal allocation/discovery policy is narrower. No UID, hardware counter, extra
entropy or separately backed-up account identifier enters derivation. The active
BIP39 seed and exact passphrase reproduce the public namespace. Wrong passphrases
produce different valid namespaces. Discovery does not recreate one-time signing
authority or trusted history; see [discovery-v1.md](discovery-v1.md).

## Coordinate encoding

All integers use unsigned fixed-width **big-endian** encoding. The context is
exactly 47 bytes, with no JSON, varints, optional fields or terminators:

| Offset | Width | Value |
| --- | --- | --- |
| 0 | 2 | Derivation version, 1 |
| 2 | 1 | Network: main=0, regtest=1 |
| 3 | 1 | Construction: segwit-pins=0, legacy=1 |
| 4 | 2 | Profile identifier |
| 6 | 32 | 28 zero bytes followed by U32BE(account_index) |
| 38 | 1 | Role: receive=0, change=1 |
| 39 | 8 | Vault index, 0 through 2^64−1 |

Reject unknown versions/enums/profiles and negative or out-of-range integers.
Language bindings must not coerce booleans, strings or floats into integers.
The version identifies the immutable profile parameters in
[`parameters.py`](../../qsb2/coldcard/parameters.py). SegWit profiles are
64,72,80,87,88,95; Legacy profiles are 92,100,108,116,124,132,140. These match
reference commit `944bc932151ea61bfd4774b6855a36a2b96b62bb` implementation-app.
They are classical forgery-work labels, not quantum security levels or a
production mainnet permission list. Device policy may reject a mathematically
specified profile; it MUST NOT silently substitute another.

## Root and purpose streams

Let H(key,data) mean HMAC-SHA512 with its full 64-byte output:

```
root = H(binary_seed, ASCII("PQSB/ROOT") || 00 || U16BE(1))

block[j] = H(root,
    ASCII("PQSB/STREAM") || 00 || coordinates47 ||
    U8(length(purposeASCII)) || purposeASCII || U32BE(vector) || U32BE(item) || U64BE(j))
```

Each stream starts with block number zero. Concatenate blocks in increasing
order, consume bytes from the beginning, and retain unused bytes for the next
read. Counters MUST NOT wrap. Purpose strings are case-sensitive ASCII:

| Purpose | vector | item | Use |
| --- | --- | --- | --- |
| `scalar-cell-shuffle` | Scalar vector number starting at 0 | 0 | Cell permutation |
| `scalar-offset` | Scalar vector number starting at 0 | Position after permutation | Candidate offsets |
| `legacy-auxiliary` | 0 | Auxiliary entry number starting at 0 | 32-byte candidates |
| `cosigner` | 0 | 0 | Ordinary per-vault key |

An entry's rejection count cannot shift another entry's stream. Root and stream
outputs are secrets: they MUST NOT enter production public exports, logs, or
host solver jobs. Seed/passphrase/network/construction/profile/account/role/index
separation follows from the keyed context; future versions use distinct version
encoding and must preserve the old implementation.

## Public wallet identity tag

Derive a public, seed-bound wallet tag separately from every secret purpose:

```
wallet_tag32 = H(root, ASCII("PQSB/WALLET-TAG") || 00 || coordinates47[0:38])[0:32]
```

The slice contains version, network, construction, profile and account, excluding
role and vault index. Both slices select bytes, not hexadecimal characters.
Export this tag in every public batch and include it in the public wallet-id
hash defined in public-v1.md. The Q recomputes the tag from its active BIP39
context for wallet comparison. Different seeds/passphrases at the same public
coordinates therefore have different tags and wallet IDs. Tags are deliberate
public HMAC outputs under a separate domain, not secret roots, scalar tables,
openings or signing authority. Public parsing cannot authenticate a supplied
tag; Q must still reconstruct and verify each receiving/input/change script.

## Unbiased sampling and shuffle

Uniform(m), for 1<=m<=2^256, produces an integer in [0,m). For m=1, return zero
without consuming bytes. Otherwise set b=bit_length(m−1), consume ceil(b/8)
stream bytes, decode big endian, mask to the low b bits and accept iff the
result is less than m. Rejected candidates consume new bytes. Modulo reduction
is forbidden because it biases most bounds. If none of 65,536 attempts is
accepted, abort derivation without output or parameter substitution.

For a vector of N cells, initialize `[0,1,...,N−1]`. For i=N−1 down through 1,
draw j=Uniform(i+1) from its `scalar-cell-shuffle` stream and swap cells i and j.
This is the complete v1 Fisher–Yates order; library shuffles are not substituted.

## Scalar distribution and commitments

The secp256k1 order n is
`FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141`.
For profile short-signature lengths D and vector size N:

```
L      = 2^(8*(max(D)−28)−1) − 1
lo     = L + 1
hi     = floor((n−1)/2) − L
width  = floor((hi−lo+1)/N)
spread = width − 2*L − 1
s      = lo + cells[position]*width + Uniform(spread)
```

Require spread>=2^200. SegWit has one vector; Legacy has four vectors with their
profile-specific sizes. Each scalar position draws from its `scalar-offset`
stream. These cells preserve low-s values and separated positive/negative
acceptance windows required by the pinned reference.

An opening is strict DER `(r,s)` followed by SIGHASH_ALL byte `01`, using
r=`3B78CE563F89A0ED9414F5AA28AD0D96D6795F9C63`. Integers use minimal positive
big-endian DER encoding, prepending a zero sign byte exactly when necessary.

SegWit commitments are HASH160(opening). Reject a duplicate commitment and draw
the next offset from the same position's stream. Legacy scalar commitments are
SHA1(opening). Legacy maintains one seen-commitment set across **all four scalar
vectors and the entire auxiliary list**. Reject a duplicate or a commitment
whose bytes satisfy BIP66's strict-DER signature encoding predicate (including
the trailing hash-type byte). Retry the same scalar cell with the next offset.

Visit vectors in numeric order and positions in their final shuffled order.
Each position allows at most 65,536 candidate attempts. A rejection limit aborts
the whole derivation; no partial result may become a vault.

## Legacy auxiliary secrets and cosigner key

For auxiliary index i, read 32-byte x candidates from `legacy-auxiliary`,
vector=0,item=i. Its commitment is `HASH160(SHA256(x))`. Reject strict-DER-shaped
commitments and duplicates against the shared Legacy seen set. Consume the
next 32 bytes of the same stream on rejection; apply the same 65,536-attempt
limit. Process auxiliary entries in increasing index after all scalar vectors.

The protocol's successive disclosed forms are x, SHA256(x), and
SHA256(SHA256(x)). These and pin tags are not public wallet export material;
only the final approved protocol disclosure may include selected values.

The ordinary per-vault cosigner scalar is `1+Uniform(n−1)` from the `cosigner`
stream, giving 1..n−1. It is derived independently of scalar-offset purposes.
An exposed cosigner public key or BIP32 branch is not the secret derivation root.

## Reproduction and test-only vector schema

Run from implementation-app with Python 3.12 or newer:

```sh
python3 tests/coldcard/test_derivation.py
python3 tests/coldcard/vectors.py
```

The second command checks committed vectors; explicit `--write` regenerates
candidate outputs and requires review. Tests use only the local qsb2 reference
classes and no external checkout or firmware harness. They import no hardware
wallet secrets. The full-secret oracle is deliberately outside `qsb2/`.

[`derivation-v1-vectors.json`](../../tests/coldcard/derivation-v1-vectors.json)
has format `pqsb-secret-test-vectors`, version 1, and an explicit NEVER FUND
warning. It is **not** the public wallet schema and MUST be rejected by public
wallet importers. It contains the known public 12-word `abandon ... about`
mnemonic, passphrase `TREZOR`, BIP39 seed, derived root, enumerable account index zero,
and 26 construction/profile/network cases at receive index zero. Each case
contains exact context bytes, every scalar/auxiliary/cosigner value, public key,
commitments, script bytes/hash and SegWit funding address. Legacy uses a bare
scriptPubKey and intentionally has no ordinary address.

The oracle's values instantiate local pinned-reference constructors, checking
spacing, uniqueness, script limits, and Legacy rejection constraints. Other
tests cover coordinate/passphrase separation, NFKD passphrase equivalence,
unbiased-rejection behavior, stream chunking, canonical enumerable account encoding, invalid
coordinates, DER equivalence/mutations and deterministic retry isolation.
This is an independently authored derivation implementation with reference
construction checks; it is not two independently implemented KDFs or a formal
cryptographic proof. Firmware interoperability must add its own matching vectors.

## Security and authority boundaries

HMAC output independence is a PRF assumption. **Scalar-cell support above 2^200
is not more than 200 bits of seed entropy.** Seed mnemonic/passphrase entropy
and quantum attacks on the seed/KDF remain separate assumptions; HMAC does not
manufacture entropy. These tests do not prove the complete quantum threat model.

Re-deriving the same coordinates deliberately recovers the same secrets. It
provides no proof that they were never disclosed. Seed restoration, an unspent
output, cancellation, a lost response, host rollback, or a reorganization MUST
NOT automatically permit a different spend. Fresh-seed provenance verification,
anti-rollback state, multi-device allocation and durable disclosure reservation
remain separate authority requirements before production signing is enabled.

The CPython test oracle makes no constant-time or zeroization guarantee. Its
immutable integers/bytes must not become a production secret-handling pattern.
It neither enables mainnet signing nor measures Q runtime/memory behavior.
