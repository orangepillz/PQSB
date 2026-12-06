# Coldcard PQSB finite public batches, version 1

This specification defines the sole supported enumerable PQSB version 1.
The test-only secret oracle is separate from production watch-only code.



This is a public-only interchange contract and development implementation. It does not enable production Q signing or establish that a key is safe to disclose. The companion app imports finite vault batches; it cannot extend them using an xpub or generate PQSB secrets. Secret fixture files in `tests/coldcard` are deliberately incompatible with this format and must never be funded.

## Wire contract

The transport is UTF-8 JSON, at most 2 MiB, with no duplicate object keys or non-JSON numeric constants. Every object has exactly the fields below. Unknown or missing fields fail validation. Hexadecimal strings use lowercase with no prefix. Arrays are ordered.

| Batch field | Required value |
| --- | --- |
| `format` | `"pqsb-public"` |
| `version` | Integer `1` |
| `purpose` | Required `"allocated"` or `"discovery"`; not part of wallet identity |
| `derivation_version` | Integer `1` |
| `network` | `"main"` or `"regtest"` |
| `construction` | `"segwit-pins"` or `"legacy"` |
| `profile` | An integer key in the corresponding table in `qsb2/coldcard/parameters.py` |
| `account` | 32 bytes, encoded as 64 lowercase hexadecimal characters |
| `wallet_tag` | 32-byte seed-derived public tag, in lowercase hexadecimal |
| `wallet_id` | 32-byte consistency identifier defined below, in lowercase hexadecimal |
| `vaults` | Array of 1 through 128 vault objects |

JSON booleans do not count as integers. Each vault object has exactly these fields:

| Vault field | Required value |
| --- | --- |
| `role` | `"receive"` or `"change"` |
| `index` | Canonical decimal **string** representing uint64: `"0"` through `"18446744073709551615"`, without leading zeros |
| `cosigner` | A valid compressed secp256k1 point, 33 bytes in lowercase hexadecimal |
| `scalar_commitments` | Array of ordered vectors of 20-byte commitments, each commitment in lowercase hexadecimal |
| `auxiliary_commitments` | Ordered array of 20-byte commitments in lowercase hexadecimal |

The index is a string so JavaScript cannot silently round coordinates above 2^53. SegWit has one scalar vector containing the profile's `N` commitments and an empty auxiliary array. Legacy has four scalar vectors of lengths `Ns` and `K` auxiliary commitments. The profile tables are authoritative; profiles are construction parameters, not a claim that the numeric label is a proven security level. Duplicate `(role,index)` coordinates and duplicate commitments anywhere in one batch are rejected. Legacy commitments must not themselves satisfy the reference strict-DER signature predicate. Commitments do not reveal scalar spacing or prove correct secret derivation; the parser cannot validate either property.

The parser reconstructs the script and checks the reference script-size and opcode bounds. It accepts no claimed address, script, balance, label, allocation cursor, or signing history as a trusted wire field.

## Account coordinate and wallet identity

The Q account coordinate is public, not additional secret entropy or a random derivation salt:

```
account = 28 zero bytes || U32BE(account_index)
wallet_id = SHA256("PQSB/WALLET\0" || U16BE(1)
                   || U8(network) || U8(construction) || U16BE(profile) || account || wallet_tag)
```

The quoted domains denote ASCII bytes including the trailing zero byte. Network codes are main=0 and regtest=1; construction codes are segwit-pins=0 and legacy=1. `account` in the second formula is the raw 32-byte coordinate. Account coordinates are enumerable and require no device UID/counter backup. This document does not establish that enrollment-counter provenance or journal durability has been implemented or validated on Q.

The `wallet_tag` is derived by the authoritative derivation-v1 specification from the active BIP39 binary seed and the wallet-level coordinates (version, network, construction, profile, account), independent of role and index. It separates seeds and passphrase wallets that share an enumerable account coordinate. It is public metadata supplied by Q; the companion accepts it without deriving or possessing the seed.

The wallet identifier is a public metadata consistency hash, **not authentication**. It does not include the vault commitments. Anyone can copy or invent a public tag and construct a consistent batch and wallet identifier. The parser cannot establish that the tag was derived from the claimed active seed. The user must verify the active wallet/account and the actual receiving script or address on Q through the eventual authenticated device workflow. A matching wallet identifier alone cannot prove device ownership or prevent replacement of vault commitments.

## Local reconstruction and API

`qsb2.coldcard.public` exposes:

- `parse_public(bytes_or_text)`: bounded JSON parsing and validation; returns an independent normalized dictionary.
- `validate_public(batch)`: validates an in-memory dictionary and copies its containers.
- `make_public_batch(network=..., construction=..., profile=..., account=..., wallet_tag=..., vaults=...)`: keyword-only export helper accepting only public material.
- `encode_public(batch)`: validated deterministic JSON bytes, with sorted object keys and no insignificant spaces.
- `wallet_identity(network, construction, profile, account, wallet_tag)`: public consistency hash.
- `reconstruct_public(batch)`: per-vault `role`, `index`, `script`, `script_pubkey` and `address`; scripts are lowercase hexadecimal.

SegWit reconstruction uses the reference `p2wsh_pins.script_of` and computes the P2WSH scriptPubKey and network address locally. Legacy reconstruction uses only the public layout methods and public dummy signatures, without invoking a secret-bearing Lock constructor, secret generator or derivation oracle. Legacy funding is the exact **bare scriptPubKey**, with `address` set to null. No conventional address is invented; subsequent funding identification uses script and outpoint. Legacy's nonstandard transaction policy and miner-submission requirements remain separate from this format.

The export helper does not accept a secret-bearing lock object. The production module never imports the test derivation oracle. This is a boundary for the new public interface, not a claim that existing unrelated application modules have been converted to watch-only operation.

## Import, allocation and recovery boundaries

Batches are immutable descriptions of finite public material. Labels, receive/change allocation, funded outpoints, and disclosure history belong in separate application state. When merging batches for a wallet identity, callers must compare each repeated coordinate's complete public material and reject conflicts; they must also prevent commitment reuse across batches. This single-batch parser cannot inspect another batch or global allocation state.

Imported material permits watch-only reconstruction and transaction coordination. It does not authorize signing, establish that a vault is unused, or restore a trusted disclosure journal. Neither an unspent output nor a recovered BIP39 seed proves absence of earlier disclosures. Q must independently enforce its durable reservation/result lifecycle and active-seed context. Recovery with missing trusted history remains fail-closed for affected signing coordinates; a preserved authorized record may permit identical result re-export according to the device protocol.

The tests cover every supported profile on both networks against reference-generated, publicly compromised fixtures, with secret constructors disabled during public reconstruction. They also cover strict field/type checks, uint64 string boundaries, public-point validation, commitment constraints, duplicate coordinates/keys, batch cardinality and input bounds. These are host protocol tests, not hardware persistence or full signing validation.

`tests/coldcard/public-v1-vectors.json` is a shared, public-only fixture containing a JSON array of 26 ordinary batch objects, one per network/construction/profile. Each array element individually conforms to this import format; the outer array is a test corpus, not a second import envelope. Its commitments and public keys correspond to the intentionally compromised derivation fixtures and must never receive funds. A test checks the entire corpus exactly against exports produced from the reference locks. Firmware consumers can use the public corpus without loading secret fixture files.

Purpose is mandatory. Pure derivation defaults to discovery. Discovery/recovery imports permanently quarantine this wallet ID, including subsequent allocated batches. Unrelated seed/passphrase wallet IDs remain independent. A purpose label is not authenticated signing authority. Canonical account reserved bytes must be zero.
