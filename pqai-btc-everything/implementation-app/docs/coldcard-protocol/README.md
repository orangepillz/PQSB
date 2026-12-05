# Shared COLDCARD Q / PQSB protocol

This directory is the authoritative coordinated specification for the two
orangepillz forks. Version 1 covers deterministic recovery, finite public
wallet batches, and PSBT/BBQr requests. Implementations must retain historical
derivation versions; never silently reinterpret a saved version.

* [Derivation](derivation-v1.md): BIP39 binary seed, public coordinates, exact
  streams and rejection rules. Secret-bearing oracle/vectors live only under
  `tests/coldcard`; the watch-only runtime must not import them.
* [Public batches](public-v1.md): strict public fields and reconstruction.
* [PSBT and BBQr](psbt-v1.md): wire format and semantic authorization contract.
* [Coordinated plan](plan.md): ownership, dependencies and compatible commits.

Deterministic key recovery is not recovery of signing permission. A missing or
stale disclosure history cannot prove an old vault unused, even if the chain
shows its funding output unspent. Public batches contain finite indexed vaults,
not an xpub or an unlimited derivation capability. Secret-dependent search stays
on the Q. Long-term secrets use no host/device random salt or additional secret
backup; public coordinates must be retained for account discovery.

C0 is protocol groundwork. Its public parser and PSBT codec do not enable a
wallet or signer, and passing their tests is not end-to-end interoperability.
No production claim is made for journal durability or hardware behavior.

## Validation

From `pqai-btc-everything/implementation-app`, with Python 3.12 or later:

```
PYTHONPATH=. python -m unittest discover -s tests/coldcard -p 'test_*.py' -v
```

All secret fixtures use a published test mnemonic and passphrase. Never fund
these fixtures with real money. Reference construction code remains in this
repository and is called by the test oracle; the public parser is separately
exercised with secret generators forbidden.
