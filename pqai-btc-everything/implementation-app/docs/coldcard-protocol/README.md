# Shared COLDCARD Q / PQSB protocol

This directory is the authoritative coordinated specification for the two
orangepillz forks. Version 1 preserves metadata-dependent deterministic recovery. Version 2 adds
seed/passphrase-only discovery; both use finite public batches and PSBT/BBQr. Implementations must retain historical
derivation versions; never silently reinterpret a saved version.

* [Derivation](derivation-v1.md): BIP39 binary seed, public coordinates, exact
  streams and rejection rules. Secret-bearing oracle/vectors live only under
  `tests/coldcard`; the watch-only runtime must not import them.
* [Enumerable derivation](derivation-v2.md) and [replacement discovery](discovery-v2.md):
  seed-only identity, bounded expansion and separate signing authority.
* [Delivery and compatibility](delivery.md): qualified source pair, evidence and limitations.
* [Public batches](public-v1.md): strict public fields and reconstruction.
* [PSBT and BBQr](psbt-v1.md): wire format and semantic authorization contract.
* [Coordinated plan](plan.md): ownership, dependencies and compatible commits.

Deterministic key recovery is not recovery of signing permission. A missing or
stale disclosure history cannot prove an old vault unused, even if the chain
shows its funding output unspent. Public batches contain finite indexed vaults,
not an xpub or an unlimited derivation capability. Secret-dependent search stays
on the Q. Long-term secrets use no host/device random salt or additional secret
backup. V1 requires retained public coordinates for account discovery. V2 regenerates
its documented enumerable coordinates on Q from the seed and exact passphrase;
no original public backup is required. The companion never receives the seed.

The coordinated simulator/Core/browser acceptance and development Q build are
complete; see the delivery record for exact tested sources and scope. Unit codec
tests alone do not establish interoperability. Physical hardware qualification
and recovery of missing one-time signing authority are not established.

## Validation

From `pqai-btc-everything/implementation-app`, with Python 3.12 or later:

```
PYTHONPATH=. python -m unittest discover -s tests/coldcard -p 'test_*.py' -v
```

All secret fixtures use a published test mnemonic and passphrase. Never fund
these fixtures with real money. Reference construction code remains in this
repository and is called by the test oracle; the public parser is separately
exercised with secret generators forbidden.
