# Coordinated implementation and compatibility ledger

Upstream reference: EspressoSystems/PQSB
`944bc932151ea61bfd4774b6855a36a2b96b62bb`. Firmware upstream base:
Coldcard/firmware `fab5f64a8346e9a1d71d0792e49bb0f1ca9422a8` with recursive
pinned submodules recorded by firmware foundation PR. Both forks preserve their
existing defaults. New functionality is opt-in until its integration gates pass.

| Work | Repository | Dependencies / delivery |
| --- | --- | --- |
| F1 reference contract and Q baseline | firmware | [merged #1](https://github.com/orangepillz/firmware/pull/1), `6c8b1e212b7137154a580682a1d39bbde4c5c6fb` |
| F2 bounded native probe and architecture | firmware | [merged #2](https://github.com/orangepillz/firmware/pull/2), `5063e33418680e55227deaa632a1c4b8ee632e49`; no production signer |
| C0 authoritative formats and fixtures | PQSB | [merged #1](https://github.com/orangepillz/PQSB/pull/1), `e68db54b65a94b11eb94c6bc03d437000079ed3e`; CLEAN at `cd8187f5`, 27 tests and hosted checks pass |
| F3 deterministic secrets, public export, durable authority | firmware | C0; active BIP39/passphrase lifecycle; finite allocation; recovery-safe journal |
| C1 public wallet mode and chain tracking | PQSB | this change on C0; public persistence/HTTP/Chrome and isolated Core regtest validation; Q export integration still pending F3 |
| F4 complete crypto and PSBT authorization | firmware | F3; full SegWit pins and Legacy engines; independent script reconstruction; disclosure persistence |
| C2 PSBT, BBQr and camera/result verification | PQSB | C1; actual wire requests, bounded local transport, reconciliation, Legacy funding PSBT |
| F5 Q review/BBQr UX and tooling | firmware | F4 + C2; resumable bounded search, result display/re-export, microSD fallback |
| F6 joint adversarial/regtest acceptance | firmware + PQSB | F5 + C2; actual rendered QR and simulator flow, consensus, mempool/mining, reorgs |
| F7 offline mainnet artifact and handoff | firmware | F6; mainnet fixtures, development-signed Q artifact, launch/test instructions |

Compatibility presently means **reference tests only**: firmware `5063e334...`
and PQSB `944bc932...`. Neither is a complete interoperable wallet. Replace this
entry with exact merged pairs and linked integration tests as implementation
lands. A protocol document or file-only roundtrip is not QR acceptance.

Every PR uses the user's gh-process-pr review workflow: isolated worktree,
independent current-head review, tests, hosted checks, refreshed base and verified
rebase merge. Keep PRs substantial and sequential. Do not publish upstream PRs,
releases, flash hardware or broadcast mainnet during this automated work.

## Authority gates carried into F3

Account coordinates may be derived from a full device UID and an authenticated
monotonic counter snapshot, with a versioned public hash encoding. This provides
seed-plus-public-coordinate recovery, not extra secret entropy. A successful
ordinary main-PIN authentication transition can allocate a fresh namespace;
blank/trick login paths cannot be assumed to advance the counter. Real hardware
identity lifetime, counter behavior and journal integration require validation.
Imported public coordinates never enroll local signing authority. Lost/stale
history gives public recovery only for old namespaces; fresh namespaces can
receive new funds. Do not automatically permit another spend of old funds.

Raw ledger rollback and torn-write behavior are separate concerns from new
namespace allocation. The firmware must either establish a current trusted
journal with its hardware/boot lifecycle or fail closed. Signing-state recovery
must not rely on chain history, a restored ordinary backup, a volatile flag,
or deterministic seed equality. No public batch or codec in C0 solves this gate.
