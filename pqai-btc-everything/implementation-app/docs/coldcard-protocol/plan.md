# Current PQSB v1 implementation scope

The shared contract is enumerable PQSB v1, using `PQSB/` domain labels,
`PQSB` PSBT proprietary keys, `pqsb-public` batches and version-1 discovery.
The active BIP39 seed and exact passphrase determine all public coordinates;
device identity and counters do not affect the mathematical namespace.

The companion owns strict public import/reconstruction, finite receive/change
allocation, persistent payment/funding intents, public backup, local Core scans,
and PSBT/BBQr result reconciliation. It must never derive or import device
secrets or run a PQSB signer. The firmware owns active-secret context, trusted
one-time history, approval, native signing, fresh-PIN commit and public transport.

Normal public exports require purpose `allocated`; discovery imports quarantine
their wallet identity permanently and grant no signing authority. Public backups
use `pqsb-watch-backup` version 1 with complete payment/funding fields. No old
schema migration or multiple derivation versions are implemented.

## Acceptance gates

- Exact shared 26 construction/profile/network secret and public vectors.
- Native payment fixtures for both constructions with independent consensus.
- Full companion unit/API and real browser import, navigation, discovery,
  allocation, PSBT/BBQr, reconciliation, backup and restart checks.
- Coordinated current-protocol device/regtest and replacement-discovery checks;
  bounded-heap and physical-hardware claims require their own evidence.
- Independent review of each change, fixes and CLEAN re-review before merge.

[Historical delivery](delivery.md) preserves earlier source-specific evidence.
It is not current-protocol acceptance. No physical-device qualification or
reconstruction of missing one-time spending authority is claimed.
