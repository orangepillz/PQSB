> **Historical delivery record:** this document and its source-specific evidence
> describe the earlier implementation. Its wire formats, commands, compatibility
> statements and measurements do not define or qualify the current sole PQSB v1
> protocol. See [current protocol](README.md) and [current derivation](derivation-v1.md).
> Evidence is retained with original attribution, not relabeled.

# Q and watch-only companion delivery

The coordinated firmware, public-only companion, PSBT/BBQr exchange, seed-only
discovery and offline mainnet acceptance gates have passed. This is development
firmware, not vendor-signed firmware or physical-device qualification.

## Compatible sources

- Companion runtime: `231da9b2cb6cddd6758ebaaa55d996743cf0c9f0`,
  [PR 4](https://github.com/orangepillz/PQSB/pull/4). This final documentation
  increment leaves runtime, authoritative wire specifications and fixtures unchanged.
- Firmware delivery merge: `d0f0001c029c3ff9cd59fabf4b0a2c9a14bf3417`,
  [PR 8](https://github.com/orangepillz/firmware/pull/8), independently CLEAN at
  `7d671cd8451abd8212a4b1e447069056fdda5440`; hosted authority/reference checks passed.
- Actual Q artifact build: `3ac9d546ee620f80dd44f7eef4779d2d3e0e43b4`.
  The later delivery receipt is documentation, not a relabeling of the build.
- Payment acceptance runtime: `8c878e484276fb69e64db4f23d982179d17e066a`,
  byte-identical production code to the artifact build.
- Replacement discovery and upstream BIP39 acceptance: earlier source
  `f21899459f136a9d0c92080d47584edcb4cf8d55`; retained evidence explicitly
  identifies that binary. Later memory improvements preserve all 52 v1/v2 vectors.

Every implementation PR followed the isolated, independent `gh-process-pr`
review/fix/re-review workflow and verified rebase merge. See [plan.md](plan.md)
and the [firmware ledger](https://github.com/orangepillz/firmware/blob/d0f0001c029c3ff9cd59fabf4b0a2c9a14bf3417/docs/pqsb/plan.md).

## Supported scope

| Construction | Profiles | Networks | Full native GUI signing exercised |
| --- | --- | --- | --- |
| SegWit pins / P2WSH | 64, 72, 80, 87, 88, 95 | main, regtest | 64, both networks |
| Legacy / bare script | 92, 100, 108, 116, 124, 132, 140 | main, regtest | 92, both networks |

All profiles have matching script/derivation vectors. Profile labels describe
upstream classical forgery-work estimates, not guaranteed quantum security or
practical Q search times. Higher-profile full searches and physical Q throughput
are unmeasured. Legacy funding/spending requires a separate accepting miner;
isolated permissive regtest mining does not establish ordinary relay support.

The watch-only boundary excludes mnemonic, passphrase, binary seed, PQSB roots,
scalar pools, auxiliary secrets and secret-bearing solver jobs. Q generates
finite public batches; the host cannot derive unlimited new addresses. PSBTv0
admission is bounded to one PQSB input, one ordinary recipient and optional fresh
PQSB change. BBQr J/P/P/T and microSD carry public data and authorized results.

## Recovery guarantees and bounds

V2 restores wallet identity and discovery from only the original BIP39 mnemonic
and exact passphrase. A replacement Q with different UID and fresh journal
regenerated 3,328 vaults in 104 wallets for a fresh companion, found all four
funded receive/change/account/construction fixtures, and mapped them to genuine
PSBT requests. Wrong passphrase, empty gaps, expansion, cancellation and fresh
restart passed. Export/readback took part in a 938.229-second host run; the
35,378,528-byte public dataset's bulk scan took 28.107 seconds.

The measured sweep was 13 profiles × 8 accounts × 2 roles × 16 indices on one
network. It is finite coverage, not proof of no funds beyond it. The
[discovery specification](discovery-v1.md) defines initial ranges, expansion,
progress and resumability. Original-device allocation is sequential and has a
global eight-account/sixteen-lifetime-vault authority bound. V1 remains unchanged
and requires retained public account metadata; it is not seed-only discovery.

All four replacement-device spend attempts were refused for missing trusted
one-time history. Neither an unspent output nor an empty journal rules out an
earlier signed, unbroadcast transaction. Safe spending requires the original
device's valid creation provenance, authenticated current authority journal and
fresh approval; restoration does not reconstruct that evidence. An exact
previously committed result may be re-exported, but another intent may not.

Devices sharing seed/passphrase share the same deterministic namespace. Their
local journals do not coordinate allocation or disclosure. Discovery imports
disable new allocation, and Q recovery cannot casually reissue ambiguously used
vaults. Historical allocations absent from the chain cannot be inferred by a
rescan. Public backups can accelerate scanning and retain labels; they are not
required for v2 discovery and do not restore signing authority.

## Tests and development artifact

The 512 KiB simulator passed SegWit live regtest in 74.987 seconds, Legacy in
823.688 seconds, ordinary P2WPKH in 13.531 seconds, and offline-mainnet SegWit /
Legacy in 39.865 / 1,557.298 seconds. Tests exercised actual browser request pixels,
native LCD frames and browser camera decoding, independent consensus, replay and
mutation rejection, exact re-export, isolated mining, reorgs and database restart.
Legacy search alone took 598.758 / 1,467.410 seconds on the two fixtures. These
are host measurements, not physical-Q estimates. Upstream BIP39 regression:
29 passed; native v1/v2 vectors: 52 passed; companion R-C suite: 134 passed.

Fresh Q1 `DEBUG_BUILD=0` build and RNG checks passed. Development key 0 signatures
on both files, header/version, DFU CRC/address, BIN/DFU equality and unsigned-build
correspondence independently verified. Version is `1.5.3Q`, signing timestamp
`2026-12-06 01:51:41 UTC`. Link-time text/data/BSS: 1,305,132 / 188 / 27,484 bytes.

| Delivered file | Bytes | SHA256 |
| --- | ---: | --- |
| firmware-signed.dfu | 1,311,029 | `f20b68a5e86ab28cd7a7a0a3f7a58dd343a674395eb714834a08568d722a525c` |
| firmware-signed.bin | 1,310,720 | `307a58e1fac0aba4840e1977fe43b29684a30aca73d1abcfe04e59bc6572dd8a` |

The external `pqsb-q-final-3ac9d546` bundle contains the actual artifacts,
generated manifest, provenance/patches, public verification key and source-specific
evidence. The repository manifest template is not an artifact record. See the
[qualified receipt](https://github.com/orangepillz/firmware/blob/d0f0001c029c3ff9cd59fabf4b0a2c9a14bf3417/docs/pqsb/delivery-record.md),
[build reproduction](https://github.com/orangepillz/firmware/blob/d0f0001c029c3ff9cd59fabf4b0a2c9a14bf3417/docs/pqsb/artifact-reproduction.md),
and [test / manual installation workflows](https://github.com/orangepillz/firmware/blob/d0f0001c029c3ff9cd59fabf4b0a2c9a14bf3417/docs/pqsb/delivery-workflows.md).
No hardware flashing, real funds, mainnet broadcast or release publication was performed.
Physical scanner optics, secure-element/flash durability, power-loss behavior and
device timings remain unvalidated. No independent security audit is claimed.

## Launch and reproduce

Use Python 3.12+ from `pqai-btc-everything/implementation-app`:

```sh
python tools/pqsb_app.py --watch-only --watch-db /absolute/path/public-wallets.sqlite3 \
  --core-regtest-url http://127.0.0.1:18443 --core-regtest-cookie /absolute/path/regtest/.cookie \
  --watch-consensus-verifier /absolute/path/qsb_verify
PYTHONPATH=. python -m unittest discover -s tests/coldcard -p 'test_*.py' -v
python tests/coldcard/vectors.py
python tests/coldcard/vectors.py --version 2
```

Follow [watch-app.md](watch-app.md) for mainnet node configuration, verifier build,
browser tests, finite allocation and payment exchange. The ordinary demo's secret
workflows are separate; always launch `--watch-only` for Q wallets. A full mainnet
history scan requires an archival synchronized local Core node; its real-world
cost has not been benchmarked. Credentials remain in the backend.
