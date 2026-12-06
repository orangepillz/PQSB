# PQSB request protocol 1: PSBTv0 and BBQr

This specification defines the sole supported enumerable PQSB version 1.
The test-only secret oracle is separate from production watch-only code.



Status: normative wire contract for coordinated implementation. The C0 codec
implements bounded PSBT parsing and lossless maps, **not payment authorization**.
The later companion and firmware PRs must implement the semantic rules below
before accepting a request. The wire fixture deliberately lacks funding data
and is not signable. Do not treat a successful codec parse as a security check.

## Transaction envelope

Use actual [BIP174 PSBTv0](https://github.com/bitcoin/bips/blob/master/bip-0174.mediawiki),
with magic `70736274ff`, a legacy-serialized unsigned transaction in global key
`00`, exactly matching input/output map counts, and absent global version or
four zero bytes at `fb`. Reject PSBTv2. CompactSize lengths, types and subtypes
must be minimal. Duplicate full keys, truncation, trailing bytes, unsigned
scriptSigs/witnesses and unsupported transaction shapes are errors.

The generic codec caps files at 512,000 bytes, each map at 1,024 records, keys
at 1,024 bytes, and transaction inputs/outputs at 256 each. PQSB requests have
a **32,768-byte device request limit** and stricter shape limits: version 2; exactly **one PQSB input**; one recipient and
optionally one PQSB change output; no additional or presigned inputs. This first
version does not support consolidation or mixing PQSB and ordinary inputs.
Legacy funding uses an ordinary externally signed PSBT, separate from a PQSB
spend request, with the exact imported bare funding script as its output. It
must not introduce a host deposit key. Funding may have multiple ordinary
inputs according to the external signer's ordinary supported PSBT policy.

For PQSB spends, include the complete funding transaction at input key `00`.
Check its txid and selected vout. SegWit also requires standard witness UTXO
key `01` and witness script key `05`; both must agree with the funding
transaction and the script reconstructed by the Q. Legacy uses the bare
scriptPubKey from the funding transaction, never a fake redeem script. Input
sighash key `03` is exactly `01000000` (SIGHASH_ALL). Reject redeem scripts,
BIP32/Taproot metadata, partial signatures, final fields, and input PSBTv2
fields on an unsigned PQSB request. Only documented standard fields and
well-formed proprietary/unknown fields are admitted by the semantic layer;
unknown fields grant no authority and must never override a known field.

The Q derives the input and any declared change from its active BIP39 context
and verifies the complete public construction. It checks all approved amounts,
fees and outputs. Recipient scripts are ordinary P2PKH, P2SH, P2WPKH, P2WSH or
P2TR. No implicit change, no arbitrary script hidden behind a recipient address,
and no unreviewed output are allowed. Public wallet identity is a comparison
aid, not proof of seed ownership. Device signing history independently decides
whether the vault may enter a new authorization.

## Proprietary namespace and fields

Keys use standard proprietary encoding: `fc || CompactSize(13) ||
ASCII("PQSB") || CompactSize(subtype)`. No extra key data is allowed
for these protocol-1 fields. Other namespaces and unrecognized generic records
are preserved byte for byte. Unknown subtypes **inside this namespace** are
rejected by the semantic layer, as are fields in the wrong scope. Standard
finalization does not erase required request fields in this protocol.

All integers inside proprietary values are unsigned big-endian. `C` means the
47-byte derivation coordinate encoding specified in derivation-v1.md. `W` is
the 32-byte wallet identifier from public-v1.md. Scope gives subtypes independent
meaning:

| Scope | Subtype | Value and requirement |
| --- | --- | --- |
| Global | 1 | `0001`, protocol version, required |
| Global | 2 | 32-byte request binding, required |
| Global | 3 | `1dcd6500 3dcd64ff 80000000 fffffffd`, locktime min/max, sequence min/max; required |
| Global | 4 | W, required |
| Global | 5 | state byte: `00` unsigned; `01` finalized; required |
| Input | 1 | C for the one owned input, required |
| Output | 1 | C for owned change only; absent on recipient |

Every coordinate's network, construction, profile and account must match W.
Change must have role `change` and a distinct, locally allocated unused vault
coordinate. The companion reserves change on request preparation and never
recycles it after cancellation. The Q must enforce allocation and disclosure
policy itself; host allocation claims are not trusted.

## Search authority and binding

Protocol 1 allows locktime in the inclusive timestamp interval
`500000000..1036870911` (exactly 2^29 values), and input sequence in the
inclusive interval `0x80000000..0xfffffffd`. These timestamps precede both
networks' genesis time; no future timelock is authorized. The sequence BIP68
disable bit stays set and every value signals replacement. The unsigned request
starts with locktime 500000000 and sequence `0x80000000`. Search enumerates
locktime first, then advances sequence. Every other transaction byte is frozen: version, input outpoint, recipient/change scripts and amounts, and thus
fee. Exhausting this finite Cartesian domain reports no solution; it must not weaken a
profile, modify an output, silently widen search authority or start a distinct
session on an already reserved vault. More search dimensions require another
reviewed protocol version.

The request binding is SHA256 of `ASCII("PQSB/REQUEST") || 00 ||
U16BE(1) || canonical_PSBT`. Here canonical_PSBT serializes maps with keys
sorted lexicographically by raw bytes; removes only global subtype 2; uses
state `00`; contains the original unsigned transaction; and has no final
unlocking records. Unknown records participate in the binding. On receipt,
the Q recomputes this binding before approval. It reserves the binding and
search session durably before any spend-enabling output can leave the device.

A completed result keeps every request record including the original binding,
changes state to `01`, replaces the global unsigned transaction with the final
locktime and sequence (still without scriptSig/witness), and adds exactly the construction's
final unlocking field: input key `08` final scriptWitness for SegWit, key `07`
final scriptSig for Legacy. Never put a PQSB witness into a partial-signature
record. The authorized result and final transaction are frozen and committed
before transport. Re-export returns the identical authorized bytes.

The companion compares a result to its stored original request. It checks both search
bounds, reconstructs the original unsigned transaction and state, strips
only the allowed final field, and requires canonical equality with the stored
request. It verifies funding, fees and the final script execution independently
before offering broadcast. A raw transaction result follows the same immutable
transaction comparison and script validation, against an explicitly selected
pending request; it has no self-authenticating request identifier. Do not select
a request solely from metadata supplied with a returned result.

## Required transport

Use the [Coinkite BBQr protocol](https://github.com/coinkite/BBQr/blob/master/BBQr.md).
Unsigned and signed PSBTs use type **P**; finalized raw transactions may use
**T**; UTF-8 public-wallet JSON uses **J**. Always include BBQr framing, even for
one QR. JSON is never a PSBT. Base32/hex and raw-deflate encoding must follow
the reference protocol; maintained implementations are pinned by the transport
PR, not fetched dynamically in the browser.

Enforce frame count at most 1,295, encoded session size at most 1,024,000
characters, and decoded/decompressed data at most 512,000 bytes for P/T and
2,097,152 bytes for J (a large public batch may instead use file transfer).
A J camera session may use an encoded cap of 4,194,304 characters. Bound memory
*during* decompression. Reject malformed characters, conflicting duplicate
frames, incompatible headers, nonuniform nonfinal chunks, impossible indexes,
trailing compression data and decompression bombs. Repeated identical and
out-of-order frames are allowed; incomplete scans never become requests.
Cancel resets assembly and stops camera tracks. Frame progress counts unique
frames. Display controls expose density, speed, pause/resume and cancellation.

The browser camera and Q scanner routes are required acceptance paths. File
upload/download and microSD remain fallbacks. Tests must separately identify
wire codec, rendered QR decoding, simulator scanner, and physical scanner
coverage. BBQr carries bytes; ownership, request binding and script validation
provide the checks needed after transport.

PQSB metadata uses proprietary prefix `PQSB`; unrelated unknown metadata follows the ordinary preservation rules. Coordinates and global protocol version are exactly U16BE(1). Bitcoin transaction version remains 2 and PSBT container version remains 0.
